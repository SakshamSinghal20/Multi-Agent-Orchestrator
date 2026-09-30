"""A single polling worker. Run with `python -m app.worker`."""

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from langgraph.types import Command

from app.db import Approval, Run, SessionLocal, Step
from app.graph import build_graph, open_checkpointer
from app.runs import append_event, transition
from app.schemas import RunStatus
from app.tools import TOOLS, Call

log = logging.getLogger(__name__)
LEASE_SECONDS = 360
# ponytail: failed tool calls retry on the next ticks with no backoff; add backoff when real external tools arrive.
MAX_ATTEMPTS = 3
WORKER_ID = f"worker-{uuid.uuid4()}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Worker:
    def __init__(self, worker_id: str | None = None, graph=None):
        self.worker_id = worker_id or f"worker-{uuid.uuid4()}"
        self.graph = graph

    def claim(self, target_run_id: uuid.UUID | None = None) -> uuid.UUID | None:
        with SessionLocal() as db:
            now = utcnow()
            filters = [
                Run.status.in_(("CREATED", "PLANNING", "EXECUTING")),
                or_(Run.lease_expires_at.is_(None), Run.lease_expires_at < now),
            ]
            if target_run_id is not None:
                filters.append(Run.id == target_run_id)
            run = db.execute(
                select(Run).where(*filters).order_by(Run.updated_at, Run.created_at)
                .with_for_update(skip_locked=True).limit(1)
            ).scalar_one_or_none()
            if run is None:
                return None
            run.lease_owner = self.worker_id
            run.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
            run_id = run.id
            db.commit()
            return run_id

    def release(self, run_id: uuid.UUID) -> None:
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run and run.lease_owner == self.worker_id:
                run.lease_owner = None
                run.lease_expires_at = None
                db.commit()

    def tick(self, target_run_id: uuid.UUID | None = None) -> bool:
        run_id = self.claim(target_run_id)
        if run_id is None:
            return False
        try:
            self.process(run_id)
        except Exception:
            # The lease is kept, so the run is retried only after it expires instead of in a tight loop.
            log.exception("Worker failed while processing run %s", run_id)
            raise
        self.release(run_id)
        return True

    def process(self, run_id: uuid.UUID) -> None:
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run is None or run.lease_owner != self.worker_id:
                return
            status = RunStatus(run.status)
        if status in (RunStatus.CREATED, RunStatus.PLANNING):
            self.run_graph(run_id, resume=False)
        elif status == RunStatus.EXECUTING:
            self.run_graph(run_id, resume=True)
            self.execute_next(run_id)

    def run_graph(self, run_id: uuid.UUID, *, resume: bool) -> None:
        def invoke(graph):
            config = {"configurable": {"thread_id": str(run_id)}}
            if resume:
                snapshot = graph.get_state(config)
                if "plan_review" in snapshot.next:
                    graph.invoke(Command(resume=True), config)
                elif snapshot.next:
                    # Recover a checkpoint interrupted after the plan DB transaction.
                    graph.invoke(None, config)
            else:
                graph.invoke({"run_id": str(run_id), "worker_id": self.worker_id}, config)

        if self.graph is not None:
            invoke(self.graph)
        else:
            with open_checkpointer() as checkpointer:
                checkpointer.setup()
                invoke(build_graph(checkpointer))

    @staticmethod
    def next_step(db, run_id: uuid.UUID) -> Step | None:
        return db.execute(select(Step).where(Step.run_id == run_id, Step.status == "PENDING")
                          .order_by(Step.position).limit(1)).scalar_one_or_none()

    def execute_next(self, run_id: uuid.UUID) -> None:
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run is None or run.status != RunStatus.EXECUTING or run.lease_owner != self.worker_id:
                return
            step = self.next_step(db, run_id)
            if step is None:
                transition(db, run_id, RunStatus.COMPLETED, expected_version=run.state_version,
                           event_type="RUN_COMPLETED", actor="worker")
                return
            tool = TOOLS.get(step.tool)
            if tool is None:
                transition(db, run_id, RunStatus.EXECUTION_FAILED, expected_version=run.state_version,
                           event_type="EXECUTION_FAILED", actor="worker", error=f"Unknown tool {step.tool}")
                return
            if tool.requires_approval:
                approval = db.execute(select(Approval).where(Approval.step_id == step.id)).scalar_one_or_none()
                if approval is None:
                    approval = Approval(run_id=run_id, step_id=step.id, payload=step.arguments, status="PENDING")
                    db.add(approval)
                    db.flush()
                    transition(db, run_id, RunStatus.AWAITING_APPROVAL, expected_version=run.state_version,
                               event_type="APPROVAL_REQUESTED", actor="worker",
                               payload={"approval_id": str(approval.id)}, commit=False)
                    db.commit()
                    return
                if approval.status != "APPROVED":
                    return
            step_id, arguments = step.id, step.arguments

        # The tool runs outside any transaction. Its Call carries the step id as the idempotency key.
        try:
            args = tool.args_model.model_validate(arguments)
            result = tool.result_model.model_validate(tool.fn(args, Call(run_id=run_id, step_id=step_id))).model_dump()
        except Exception as exc:
            self.record_failure(run_id, step_id, exc)
            return

        with SessionLocal() as db:
            run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
            if run.status != RunStatus.EXECUTING or run.lease_owner != self.worker_id:
                return
            step = db.get(Step, step_id)
            step.status, step.result, step.error = "COMPLETED", result, None
            step.attempts += 1
            append_event(db, run_id, "STEP_COMPLETED", "worker", {"step_id": str(step_id), "result": result})
            if self.next_step(db, run_id) is None:
                transition(db, run_id, RunStatus.COMPLETED, expected_version=run.state_version,
                           event_type="RUN_COMPLETED", actor="worker", commit=False)
            db.commit()

    def record_failure(self, run_id: uuid.UUID, step_id: uuid.UUID, exc: Exception) -> None:
        with SessionLocal() as db:
            run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
            step = db.get(Step, step_id)
            step.attempts += 1
            step.error = f"{type(exc).__name__}: {exc}"[:500]
            append_event(db, run_id, "STEP_FAILED", "worker",
                         {"step_id": str(step_id), "attempt": step.attempts, "error": step.error})
            if step.attempts >= MAX_ATTEMPTS:
                step.status = "FAILED"
                transition(db, run_id, RunStatus.EXECUTION_FAILED, expected_version=run.state_version,
                           event_type="EXECUTION_FAILED", actor="worker", error=step.error, commit=False)
            db.commit()


def claim(db) -> uuid.UUID | None:
    """Compatibility entry point for the upstream worker's planning lease API."""
    return Worker(WORKER_ID).claim()


def process(graph, run_id: uuid.UUID) -> None:
    worker = Worker(WORKER_ID, graph)
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        already_claimed = run is not None and run.lease_owner == WORKER_ID
    if already_claimed:
        try:
            worker.process(run_id)
        finally:
            worker.release(run_id)
    else:
        worker.tick(run_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    with open_checkpointer() as checkpointer:
        checkpointer.setup()
        worker = Worker(graph=build_graph(checkpointer))
        log.info("Worker %s started", worker.worker_id)
        while True:
            try:
                time.sleep(0.5 if worker.tick() else 1)
            except KeyboardInterrupt:
                break
            except Exception:
                time.sleep(2)


if __name__ == "__main__":
    main()
