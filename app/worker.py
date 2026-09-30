"""A single polling worker. Run with `python -m app.worker`."""

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import or_, select
from langgraph.types import Command

from app.config import settings
from app.db import Approval, Outbox, Run, SessionLocal, Step
from app.graph import build_graph, open_checkpointer
from app.runs import append_event, transition
from app.schemas import RunStatus

log = logging.getLogger(__name__)
LEASE_SECONDS = 360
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
            log.exception("Worker failed while processing run %s", run_id)
            raise
        finally:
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

    def execute_next(self, run_id: uuid.UUID) -> None:
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run is None or run.status != RunStatus.EXECUTING or run.lease_owner != self.worker_id:
                return
            step = db.execute(
                select(Step).where(Step.run_id == run_id, Step.status == "PENDING")
                .order_by(Step.position).limit(1)
            ).scalar_one_or_none()
            if step is None:
                transition(db, run_id, RunStatus.COMPLETED, expected_version=run.state_version,
                           event_type="RUN_COMPLETED", actor="worker")
                return
            if step.tool == "text.echo":
                step.result = {"text": step.arguments["text"]}
                step.status = "COMPLETED"
                append_event(db, run_id, "STEP_COMPLETED", "worker", {"step_id": str(step.id), "result": step.result})
                remaining = db.execute(select(Step.id).where(
                    Step.run_id == run_id, Step.status == "PENDING", Step.id != step.id
                ).limit(1)).first()
                if remaining is None:
                    transition(db, run_id, RunStatus.COMPLETED, expected_version=run.state_version,
                               event_type="RUN_COMPLETED", actor="worker", commit=False)
                db.commit()
                return
            if step.tool != "inbox.send":
                transition(db, run_id, RunStatus.EXECUTION_FAILED, expected_version=run.state_version,
                           event_type="EXECUTION_FAILED", actor="worker", error=f"Unsupported tool {step.tool}")
                return
            approval = db.execute(select(Approval).where(Approval.step_id == step.id)).scalar_one_or_none()
            if approval is None:
                approval = Approval(run_id=run_id, step_id=step.id,
                                    payload={"message": step.arguments["message"]}, status="PENDING")
                db.add(approval)
                db.flush()
                db.add(Outbox(run_id=run_id, step_id=step.id, approval_id=approval.id,
                              delivery_key=uuid.uuid4(), payload=approval.payload,
                              status="PENDING", attempts=0))
                transition(db, run_id, RunStatus.AWAITING_APPROVAL, expected_version=run.state_version,
                           event_type="APPROVAL_REQUESTED", actor="worker",
                           payload={"approval_id": str(approval.id)}, commit=False)
                db.commit()
                return
            if approval.status != "APPROVED":
                return
            outbox = db.execute(select(Outbox).where(Outbox.step_id == step.id)).scalar_one()
            if outbox.next_attempt_at and outbox.next_attempt_at > utcnow():
                return
            delivery_key = outbox.delivery_key
            message = outbox.payload["message"]
            db.rollback()  # Do not hold a transaction over HTTP.

        try:
            response = httpx.post(f"{settings.inbox_url}/deliveries", json={
                "delivery_key": str(delivery_key), "run_id": str(run_id), "message": message,
            }, timeout=10)
            response.raise_for_status()
            delivery_id = response.json()["id"]
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            with SessionLocal() as db:
                outbox = db.execute(select(Outbox).where(Outbox.delivery_key == delivery_key)).scalar_one()
                outbox.attempts += 1
                outbox.last_error = str(exc)[:500]
                outbox.next_attempt_at = utcnow() + timedelta(seconds=min(60, 2 ** min(outbox.attempts, 6)))
                append_event(db, run_id, "DELIVERY_RETRY", "worker", {"attempt": outbox.attempts,
                             "error": outbox.last_error})
                db.commit()
            return

        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run.status != RunStatus.EXECUTING or run.lease_owner != self.worker_id:
                return
            step = db.execute(select(Step).where(Step.run_id == run_id, Step.status == "PENDING")
                              .order_by(Step.position).limit(1)).scalar_one()
            outbox = db.execute(select(Outbox).where(Outbox.delivery_key == delivery_key)).scalar_one()
            step.status = "COMPLETED"
            step.result = {"delivery_id": delivery_id, "delivery_key": str(delivery_key)}
            outbox.status = "DELIVERED"
            outbox.attempts += 1
            outbox.last_error = None
            outbox.delivered_at = utcnow()
            append_event(db, run_id, "STEP_COMPLETED", "worker", {"step_id": str(step.id), "result": step.result})
            transition(db, run_id, RunStatus.COMPLETED, expected_version=run.state_version,
                       event_type="RUN_COMPLETED", actor="worker", commit=False)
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
