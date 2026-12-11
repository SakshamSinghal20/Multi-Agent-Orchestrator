import uuid
from pathlib import Path

import ollama

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import logs
from app.config import settings
from app.db import AuditEvent, Plan, Run, SessionLocal, Step, engine
from app.runs import create_run, transition
from app.schemas import DecisionIn, EventOut, PlanOut, RunCreate, RunOut, RunStatus
from app.performance import summarize_events
from app.preferences import router as preferences_router, profile_snapshot
from app.revisions import router as revisions_router
from app.conversation import router as conversation_router
from app.run_controls import router as controls_router
from app.auth import AuthMiddleware, router as auth_router
from app.assistant import router as assistant_router
from app.assistant.datasets import router as datasets_router
from app.assistant.editing import router as editing_router
from app.research_history import router as history_router

ROOT = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT / "research"  # the research page (deep mode), served at /research
APP_DIR = ROOT / "web" / "dist"  # the React app, built by `npm run build` in web/

logs.setup()
app = FastAPI(title="Multi-Agent Task Orchestrator", version="0.1.0")
app.add_middleware(AuthMiddleware)
app.include_router(auth_router)
app.include_router(preferences_router)
app.include_router(revisions_router)
app.include_router(conversation_router)
app.include_router(controls_router)
app.include_router(assistant_router)
app.include_router(datasets_router)
app.include_router(editing_router)
app.include_router(history_router)
app.mount("/assets", StaticFiles(directory=APP_DIR / "assets", check_dir=False), name="assets")


def get_db():
    with SessionLocal() as db:
        yield db


# --- request ids and the one error format ---

@app.middleware("http")
async def add_request_id(request: Request, call_next):
    request.state.request_id = f"req_{uuid.uuid4().hex[:16]}"
    logs.request_id.set(request.state.request_id)
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    if request.url.path.startswith('/api/v1'):
        response.headers['Cache-Control'] = 'no-store'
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
    page = APP_DIR / "index.html"
    if not page.exists():
        return HTMLResponse("<p>The web app isn't built. Run <code>npm install && npm run build</code> in "
                            "<code>web/</code>, or use its dev server (<code>npm run dev</code>).</p>", 503)
    return FileResponse(page, headers={"Cache-Control": "no-cache"})


@app.get("/research", include_in_schema=False)
def research():
    return FileResponse(WEB_DIR / "index.html")


def model_available() -> bool:
    """Whether any model in the chain can answer: an Ollama model must be pulled; hosted ones aren't checked locally."""
    for name in (settings.llm_model, *settings.llm_fallbacks):
        provider, _, model = name.partition(":")
        if provider != "ollama":
            return True
        try:
            if any(m.model == model for m in ollama.Client(timeout=3).list().models):
                return True
        except Exception:
            pass
    return False


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        return JSONResponse({"status": "degraded", "database": "unavailable"}, status_code=503)
    ollama = model_available()
    result = {"status": "ok" if ollama else "degraded", "database": "ok",
              "ollama": "ok" if ollama else "model unavailable"}
    return JSONResponse(result, status_code=200 if ollama else 503)


@app.get('/ready')
def ready():
    from app.readiness import readiness
    checks = readiness()
    return JSONResponse({'status':'ready' if all(checks.values()) else 'not_ready', 'checks':checks},
                        status_code=200 if all(checks.values()) else 503)


@app.post("/api/v1/runs", status_code=201, response_model=RunOut)
def post_run(body: RunCreate, db: Session = Depends(get_db)):
    from app.auth import current_owner, enforce_run_limit
    enforce_run_limit(db)
    context = {"preferences": profile_snapshot(db)} if body.use_preferences else {}
    return create_run(db, body.goal, owner=current_owner(), context=context)


def run_or_404(db: Session, run_id: uuid.UUID) -> Run:
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    from app.auth import require_run_owner
    require_run_owner(run)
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
    run = run_or_404(db, run_id)
    plan = db.execute(select(Plan).where(Plan.run_id == run_id, Plan.version == run.plan_version)
                      .options(selectinload(Plan.steps))).scalar_one_or_none()
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan is not ready")
    return plan


@app.get("/api/v1/runs/{run_id}/metrics")
def get_metrics(run_id: uuid.UUID, db: Session = Depends(get_db)):
    run_or_404(db, run_id)
    events = db.execute(select(AuditEvent).where(AuditEvent.run_id == run_id)
                        .order_by(AuditEvent.sequence)).scalars().all()
    return summarize_events([{"event_type": e.event_type, "payload": e.payload,
                              "occurred_at": e.occurred_at.isoformat()} for e in events])


def locked_run(db: Session, run_id: uuid.UUID) -> Run:
    run = db.execute(select(Run).where(Run.id == run_id).with_for_update()
                     .execution_options(populate_existing=True)).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    from app.auth import require_run_owner
    require_run_owner(run)
    return run


# The operator's two pauses: (status, decision) -> (new status, audit event).
DECISIONS = {
    (RunStatus.PLAN_READY, "confirm"): (RunStatus.EXECUTING, "PLAN_CONFIRMED"),
    (RunStatus.PLAN_READY, "reject"): (RunStatus.REJECTED, "PLAN_REJECTED"),
    (RunStatus.AWAITING_APPROVAL, "approve"): (RunStatus.EXECUTING, "STEP_APPROVED"),
    (RunStatus.AWAITING_APPROVAL, "reject"): (RunStatus.REJECTED, "STEP_REJECTED"),
}


@app.post("/api/v1/runs/{run_id}/decision", response_model=RunOut)
def decide(run_id: uuid.UUID, body: DecisionIn, db: Session = Depends(get_db)):
    """Confirm/reject the plan, or approve/reject the step waiting for approval. The worker resumes the graph."""
    run = locked_run(db, run_id)
    move = DECISIONS.get((RunStatus(run.status), body.decision))
    if move is None or run.state_version != body.expected_version:
        raise HTTPException(status_code=409, detail=f"Decision {body.decision!r} is stale or not allowed while {run.status}")
    target, event_type = move
    payload = {}
    if run.status == RunStatus.AWAITING_APPROVAL:
        step = db.execute(select(Step).where(Step.run_id == run_id, Step.status == "AWAITING_APPROVAL")).scalar_one()
        payload = {"step_id": str(step.id)}
        if body.decision == 'approve' and step.tool == 'notify.email':
            from app.email_preview import build_preview
            from app.auth import auth_mode
            try:
                preview = build_preview(db, run)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            if (body.preview_digest is not None and body.preview_digest != preview['digest']) or (auth_mode() == 'accounts' and body.preview_digest is None):
                raise HTTPException(409, 'Review the current email preview before approving')
            context = dict(run.context or {})
            context['email_approvals'] = {**context.get('email_approvals', {}), str(step.id): preview}
            run.context = context
        if target == RunStatus.REJECTED:
            step.status = "REJECTED"
    transition(db, run_id, target, expected_version=run.state_version,
               event_type=event_type, actor="operator", payload=payload)
    return run


@app.get('/api/v1/runs/{run_id}/email-preview')
def email_preview(run_id: uuid.UUID, db: Session = Depends(get_db)):
    from app.email_preview import build_preview
    run = run_or_404(db, run_id)
    try:
        return build_preview(db, run)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


# The React app routes its own pages in the browser (/login, /signup, /chat/<id>), so any other address that isn't
# the API or the built files gets the app, which shows its own "not found" page. Declared last, so every real
# route above matches first.
@app.get("/{path:path}", include_in_schema=False)
def app_page(path: str):
    if path.startswith(("api/", "assets/")):
        raise HTTPException(status_code=404, detail="Not found")
    return index()
