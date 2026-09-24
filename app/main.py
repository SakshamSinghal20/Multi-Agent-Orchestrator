import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, init_db
from app.models import Run
from app.providers import TOOL_REGISTRY
from app.service import confirm_plan, create_run, decide_approval, serialize_run, worker_loop


WEB_DIR = Path(__file__).resolve().parent.parent / "web"
stop_worker = threading.Event()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if settings.embedded_worker:
        stop_worker.clear()
        thread = threading.Thread(target=worker_loop, args=(stop_worker,), daemon=True)
        thread.start()
    yield
    stop_worker.set()


app = FastAPI(title="Multi-Agent Task Orchestrator", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


def get_db():
    with SessionLocal() as db:
        yield db


class RunCreate(BaseModel):
    goal: str = Field(min_length=10, max_length=2000)
    recipient: str = Field(min_length=3, max_length=320)
    source_urls: list[str] = Field(default_factory=list)

    @field_validator("goal")
    @classmethod
    def valid_goal(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 10:
            raise ValueError("Describe the goal in at least 10 characters")
        if not re.search(r"\bpric(?:e|es|ing)\b", cleaned, re.IGNORECASE):
            raise ValueError("This version supports pricing research goals. Include what pricing you want to compare.")
        return cleaned

    @field_validator("recipient")
    @classmethod
    def valid_recipient(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", cleaned):
            raise ValueError("Enter a valid email address")
        return cleaned

    @field_validator("source_urls")
    @classmethod
    def valid_urls(cls, value: list[str]) -> list[str]:
        cleaned = [url.strip() for url in value if url.strip()]
        if len(cleaned) not in (0, 3):
            raise ValueError("Enter exactly three source URLs, or leave them blank for sample data")
        if any(not url.startswith("https://") for url in cleaned):
            raise ValueError("Source URLs must start with https://")
        if cleaned and any(urlparse(url).hostname not in settings.allowed_source_domains for url in cleaned):
            raise ValueError("Add each source host to ALLOWED_SOURCE_DOMAINS before starting the run")
        return cleaned


class PlanConfirmation(BaseModel):
    state_version: int


class ApprovalDecision(BaseModel):
    decision: str
    state_version: int
    reason: str = ""


def error_from(exc: Exception) -> HTTPException:
    return HTTPException(status_code=404 if isinstance(exc, LookupError) else 409, detail=str(exc))


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/health")
def health():
    return {"status": "ok", "delivery_mode": settings.delivery_mode}


@app.get("/api/v1/tools")
def tools():
    return [{"name": name, **meta} for name, meta in TOOL_REGISTRY.items()]


@app.post("/api/v1/runs", status_code=201)
@app.post("/runs", status_code=201, include_in_schema=False)
def post_run(payload: RunCreate, db: Session = Depends(get_db)):
    run = create_run(db, payload.goal, payload.recipient, payload.source_urls)
    return serialize_run(db, run)


@app.get("/api/v1/runs")
def list_runs(db: Session = Depends(get_db)):
    runs = db.execute(select(Run).order_by(Run.created_at.desc()).limit(40)).scalars().all()
    return [{"id": run.id, "goal": run.goal, "status": run.status, "created_at": run.created_at.isoformat()} for run in runs]


@app.get("/api/v1/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return serialize_run(db, run)


@app.post("/api/v1/runs/{run_id}/confirm")
def post_confirm(run_id: str, payload: PlanConfirmation, db: Session = Depends(get_db)):
    try:
        run = confirm_plan(db, run_id, payload.state_version)
    except (LookupError, ValueError) as exc:
        raise error_from(exc) from exc
    return serialize_run(db, run)


@app.post("/api/v1/approvals/{approval_id}/decision")
def post_decision(approval_id: str, payload: ApprovalDecision, db: Session = Depends(get_db)):
    try:
        run = decide_approval(db, approval_id, payload.decision, payload.state_version, payload.reason)
    except (LookupError, ValueError) as exc:
        raise error_from(exc) from exc
    return serialize_run(db, run)


@app.get("/api/v1/runs/{run_id}/report", response_class=PlainTextResponse)
def get_report(run_id: str, db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if run is None or run.report is None:
        raise HTTPException(status_code=404, detail="Report is not available yet")
    return PlainTextResponse(run.report, headers={"Content-Disposition": f'attachment; filename="report-{run.id[:8]}.txt"'})
