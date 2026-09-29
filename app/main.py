import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.db import AuditEvent, Run, SessionLocal, engine
from app.runs import create_run
from app.schemas import EventOut, RunCreate, RunOut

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


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        return JSONResponse({"status": "degraded", "database": str(exc)[:200]}, status_code=503)
    return {"status": "ok", "database": "ok"}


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
