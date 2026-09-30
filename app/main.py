import uuid
from datetime import datetime, timezone
from pathlib import Path

import ollama

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import settings
from app.db import Approval, AuditEvent, Decision, Outbox, Plan, Run, SessionLocal, engine
from app.runs import create_run, transition
from app.schemas import ApprovalOut, DecisionIn, EventOut, PlanOut, RunCreate, RunOut, RunStatus

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

app = FastAPI(title="Multi-Agent Task Orchestrator", version="0.1.0")


def get_db():
    with SessionLocal() as db:
        yield db


# --- request ids and the one error format ---

@app.middleware("http")
async def add_request_id(request: Request, call_next):
    request.state.request_id = f"req_{uuid.uuid4().hex[:16]}"
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


def error_response(request: Request, status: int, code: str, message: str, details: dict | None = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {
        "code": code,
        "message": message,
        "request_id": getattr(request.state, "request_id", None),
        "details": details or {},
    }})


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 409: "CONFLICT"}.get(exc.status_code, "HTTP_ERROR")
    return error_response(request, exc.status_code, code, str(exc.detail))


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    fields = [
        {"field": ".".join(str(part) for part in err["loc"][1:]) or err["loc"][0], "message": err["msg"]}
        for err in exc.errors()
    ]
    message = "; ".join(f"{f['field']}: {f['message']}" for f in fields)
    return error_response(request, 422, "VALIDATION_ERROR", message, {"fields": fields})


# --- routes ---

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")


def model_available() -> bool:
    """Whether the planner's Ollama model is pulled. Other providers aren't checked locally."""
    provider, _, model = settings.llm_model.partition(":")
    if provider != "ollama":
        return True
    try:
        return any(m.model == model for m in ollama.Client(timeout=3).list().models)
    except Exception:
        return False


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        return JSONResponse({"status": "degraded", "database": str(exc)[:200]}, status_code=503)
    ollama = model_available()
    result = {"status": "ok" if ollama else "degraded", "database": "ok",
              "ollama": "ok" if ollama else "model unavailable"}
    return JSONResponse(result, status_code=200 if ollama else 503)


@app.post("/api/v1/runs", status_code=201, response_model=RunOut)
def post_run(body: RunCreate, db: Session = Depends(get_db)):
    return create_run(db, body.goal)


def run_or_404(db: Session, run_id: uuid.UUID) -> Run:
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


@app.get("/api/v1/runs/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, db: Session = Depends(get_db)):
    return run_or_404(db, run_id)


@app.get("/api/v1/runs/{run_id}/events", response_model=list[EventOut])
def get_events(run_id: uuid.UUID, after_sequence: int = Query(0, ge=0), db: Session = Depends(get_db)):
    run_or_404(db, run_id)
    return db.execute(
        select(AuditEvent)
        .where(AuditEvent.run_id == run_id, AuditEvent.sequence > after_sequence)
        .order_by(AuditEvent.sequence)
    ).scalars().all()


@app.get("/api/v1/runs/{run_id}/plan", response_model=PlanOut)
def get_plan(run_id: uuid.UUID, db: Session = Depends(get_db)):
    run_or_404(db, run_id)
    plan = db.execute(select(Plan).where(Plan.run_id == run_id).options(selectinload(Plan.steps))).scalar_one_or_none()
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan is not ready")
    return plan


def locked_run(db: Session, run_id: uuid.UUID) -> Run:
    run = db.execute(select(Run).where(Run.id == run_id).with_for_update()
                     .execution_options(populate_existing=True)).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


@app.post("/api/v1/runs/{run_id}/decision", response_model=RunOut)
def plan_decision(run_id: uuid.UUID, body: DecisionIn, db: Session = Depends(get_db)):
    if body.decision not in ("confirm", "reject"):
        raise HTTPException(status_code=422, detail="Plan decision must be confirm or reject")
    run = locked_run(db, run_id)
    if run.status != RunStatus.PLAN_READY or run.state_version != body.expected_version:
        raise HTTPException(status_code=409, detail="Plan decision is stale or unavailable")
    target = RunStatus.EXECUTING if body.decision == "confirm" else RunStatus.REJECTED
    db.add(Decision(run_id=run_id, kind="plan", value=body.decision, state_version=run.state_version + 1))
    transition(db, run_id, target, expected_version=run.state_version,
               event_type="PLAN_CONFIRMED" if body.decision == "confirm" else "PLAN_REJECTED",
               actor="operator", commit=False)
    db.commit()
    return run


@app.get("/api/v1/runs/{run_id}/approvals", response_model=list[ApprovalOut])
def get_approvals(run_id: uuid.UUID, db: Session = Depends(get_db)):
    run_or_404(db, run_id)
    return db.execute(select(Approval).where(Approval.run_id == run_id)
                      .order_by(Approval.created_at)).scalars().all()


@app.post("/api/v1/runs/{run_id}/approvals/{approval_id}/decision", response_model=RunOut)
def approval_decision(run_id: uuid.UUID, approval_id: uuid.UUID, body: DecisionIn,
                      db: Session = Depends(get_db)):
    if body.decision not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail="Approval decision must be approve or reject")
    run = locked_run(db, run_id)
    approval = db.execute(select(Approval).where(Approval.id == approval_id,
                                                  Approval.run_id == run_id).with_for_update()).scalar_one_or_none()
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found")
    if run.status != RunStatus.AWAITING_APPROVAL or approval.status != "PENDING" or run.state_version != body.expected_version:
        raise HTTPException(status_code=409, detail="Approval decision is stale or unavailable")
    approval.status = "APPROVED" if body.decision == "approve" else "REJECTED"
    approval.decided_at = datetime.now(timezone.utc)
    target = RunStatus.EXECUTING if body.decision == "approve" else RunStatus.REJECTED
    if body.decision == "reject":
        outbox = db.execute(select(Outbox).where(Outbox.approval_id == approval_id)).scalar_one()
        outbox.status = "CANCELLED"
    db.add(Decision(run_id=run_id, kind="approval", value=body.decision, state_version=run.state_version + 1))
    transition(db, run_id, target, expected_version=run.state_version,
               event_type="SEND_APPROVED" if body.decision == "approve" else "SEND_REJECTED",
               actor="operator", payload={"approval_id": str(approval_id)}, commit=False)
    db.commit()
    return run
