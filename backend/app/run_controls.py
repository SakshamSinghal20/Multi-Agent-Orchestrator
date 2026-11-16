"""History, cooperative cancellation and resumable progress updates."""
import asyncio
import json
import time
import uuid
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from app.db import AuditEvent, Run, SessionLocal
from app.runs import transition
from app.schemas import RunOut, RunStatus, TRANSITIONS

router = APIRouter(prefix='/api/v1')

class CancelIn(BaseModel):
    expected_version: int = Field(ge=1)

@router.get('/runs', response_model=list[RunOut])
def history(q: str = Query('', max_length=200), limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=10000)):
    from app.auth import current_owner
    with SessionLocal() as db:
        return list(db.scalars(select(Run).where(Run.owner == current_owner(), Run.goal.icontains(q, autoescape=True))
                    .order_by(Run.created_at.desc(), Run.id).offset(offset).limit(limit)))

@router.post('/runs/{run_id}/cancel', response_model=RunOut)
def cancel(run_id: uuid.UUID, body: CancelIn):
    from app.auth import require_run_owner
    with SessionLocal() as db:
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
        require_run_owner(run)
        if run.status == 'ABORTED':
            return run
        if run.state_version != body.expected_version or RunStatus.ABORTED not in TRANSITIONS[RunStatus(run.status)]:
            raise HTTPException(409, 'Run changed or is already finished; reload before cancelling')
        return transition(db, run.id, RunStatus.ABORTED, expected_version=body.expected_version,
                          event_type='RUN_CANCELLED', actor='operator')

@router.get('/runs/{run_id}/stream')
async def stream(run_id: uuid.UUID, request: Request, after_sequence: int = Query(0, ge=0)):
    from app.auth import current_owner, require_run_owner, auth_mode, session_identity, COOKIE_NAME
    owner = current_owner()
    with SessionLocal() as db:
        require_run_owner(db.get(Run, run_id))
    try:
        cursor = max(after_sequence, int(request.headers.get('last-event-id', '0')))
        if cursor < 0: raise ValueError()
    except ValueError:
        raise HTTPException(422, 'Invalid Last-Event-ID')
    async def events():
        nonlocal cursor
        deadline = time.monotonic() + 55
        while time.monotonic() < deadline and not await request.is_disconnected():
            if auth_mode() == 'accounts':
                identity = await asyncio.to_thread(session_identity, request.cookies.get(COOKIE_NAME))
                if identity is None or identity[0] != owner:
                    return
            with SessionLocal() as db:
                run = db.get(Run, run_id)
                if run is None or run.owner != owner: return
                rows = db.scalars(select(AuditEvent).where(AuditEvent.run_id == run_id, AuditEvent.sequence > cursor)
                                  .order_by(AuditEvent.sequence).limit(100)).all()
                terminal = not TRANSITIONS[RunStatus(run.status)]
                batch = [(e.sequence, e.event_type, e.payload) for e in rows]
            for sequence, event_type, payload in batch:
                cursor = sequence
                yield f'id: {sequence}\nevent: progress\ndata: {json.dumps({"sequence": sequence, "event_type": event_type, "payload": payload}, default=str)}\n\n'
            if terminal and len(batch) < 100: return
            yield ': keep-alive\n\n'
            await asyncio.sleep(1)
    return StreamingResponse(events(), media_type='text/event-stream', headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})
