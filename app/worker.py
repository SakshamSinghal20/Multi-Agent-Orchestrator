"""Leases runs that need work and drives them through the graph. Run with: python -m app.worker"""

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

from langgraph.types import Command
from sqlalchemy import or_, select

from app.db import Run, SessionLocal
from app.graph import build_graph, open_checkpointer
from app.schemas import RunStatus
from app.tools import sync_registry

log = logging.getLogger(__name__)
# ponytail: fixed lease, no heartbeat. A run whose steps take longer than this can be picked up twice;
# the lease check before every write and the tools' idempotency keys keep that safe. Add a heartbeat if runs get long.
LEASE_SECONDS = 360


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Worker:
    def __init__(self, worker_id: str | None = None, graph=None):
        self.worker_id = worker_id or f"worker-{uuid.uuid4()}"
        self.graph = graph

    def claim(self, target_run_id: uuid.UUID | None = None) -> uuid.UUID | None:
        """Lease the run that has waited longest. CREATED/PLANNING need planning; EXECUTING means the operator
        confirmed or approved (or a worker died mid-run). PLAN_READY and AWAITING_APPROVAL wait for the operator."""
        with SessionLocal() as db:
            now = utcnow()
            filters = [
                Run.status.in_((RunStatus.CREATED, RunStatus.PLANNING, RunStatus.EXECUTING)),
                or_(Run.lease_until.is_(None), Run.lease_until < now),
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
            run.lease_until = now + timedelta(seconds=LEASE_SECONDS)
            run_id = run.id
            db.commit()
            return run_id

    def release(self, run_id: uuid.UUID) -> None:
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run and run.lease_owner == self.worker_id:
                run.lease_owner = None
                run.lease_until = None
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
        if self.graph is not None:
            self.run_graph(self.graph, run_id, status)
        else:
            with open_checkpointer() as checkpointer:
                self.run_graph(build_graph(checkpointer), run_id, status)

    def run_graph(self, graph, run_id: uuid.UUID, status: RunStatus) -> None:
        config = {"configurable": {"thread_id": str(run_id), "worker_id": self.worker_id}}
        if status in (RunStatus.CREATED, RunStatus.PLANNING):
            graph.invoke({"run_id": str(run_id)}, config)
            return
        snapshot = graph.get_state(config)
        if snapshot.interrupts:
            graph.invoke(Command(resume=True), config)  # the decision itself is in runs.status
        elif snapshot.next:
            graph.invoke(None, config)  # a worker died mid-run: continue from the last checkpoint
        else:
            log.warning("Run %s is %s but its graph has nothing left to run", run_id, status)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    with open_checkpointer() as checkpointer:
        checkpointer.setup()  # creates/updates LangGraph's checkpoint tables; idempotent
        sync_registry()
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
