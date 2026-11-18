"""Leases runs that need work and drives them through the graph. Run with: python -m app.worker"""

import logging
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from langgraph.types import Command
from sqlalchemy import or_, select, update

from app.db import Run, SessionLocal
from app.graph import build_graph, open_checkpointer
from app.schemas import RunStatus
from app.tools import sync_registry
from app.runtime import research_session, measure
from app.followup import followup_scope
from app.runs import append_event

log = logging.getLogger(__name__)
# A worker renews its lease every LEASE_SECONDS / 3 while it drives a run, so a long step (minutes of page fetches
# and LLM calls) keeps it. A worker that dies stops renewing, and another claims the run within LEASE_SECONDS.
LEASE_SECONDS = 360


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Worker:
    def __init__(self, worker_id: str | None = None, graph=None):
        self.worker_id = worker_id or f"worker-{uuid.uuid4()}"
        self.graph = graph
        self.pickup_delay_seconds = 0.0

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
            self.pickup_delay_seconds = max(0.0, (now - run.updated_at).total_seconds())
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
        stop = threading.Event()
        heartbeat = threading.Thread(target=self.renew_lease, args=(run_id, stop), daemon=True)
        heartbeat.start()
        started = time.perf_counter()
        with research_session(str(run_id)) as session, followup_scope():
            try:
                with measure("worker"):
                    self.process(run_id)
            except Exception:
                # The lease is kept, so the run is retried only after it expires instead of in a tight loop.
                log.exception("Worker failed while processing run %s", run_id)
                raise
            finally:
                stop.set()
                heartbeat.join()
                self.record_metrics(run_id, session.snapshot(), time.perf_counter() - started)
        self.release(run_id)
        return True

    def record_metrics(self, run_id, metrics, wall_seconds):
        """A failed metrics write must not turn completed work into a tool retry."""
        try:
            with SessionLocal() as db:
                run = db.get(Run, run_id)
                if run is not None and run.lease_owner == self.worker_id:
                    append_event(db, run_id, "WORKER_METRICS", self.worker_id, {
                        "session_id": str(uuid.uuid4()), "metrics": metrics,
                        "wall_seconds": wall_seconds, "worker_pickup_seconds": self.pickup_delay_seconds})
                    db.commit()
        except Exception:
            log.warning("Could not persist metrics for run %s", run_id, exc_info=True)

    def renew_lease(self, run_id: uuid.UUID, stop: threading.Event) -> None:
        while not stop.wait(LEASE_SECONDS / 3):
            with SessionLocal() as db:
                db.execute(update(Run).where(Run.id == run_id, Run.lease_owner == self.worker_id)
                           .values(lease_until=utcnow() + timedelta(seconds=LEASE_SECONDS)))
                db.commit()

    def process(self, run_id: uuid.UUID) -> None:
        with SessionLocal() as db:
            run = db.get(Run, run_id)
            if run is None or run.lease_owner != self.worker_id:
                return
            status = RunStatus(run.status)
            round_number = (run.context or {}).get("planning_round", 1)
        if self.graph is not None:
            self.run_graph(self.graph, run_id, status, round_number)
        else:
            with open_checkpointer() as checkpointer:
                self.run_graph(build_graph(checkpointer), run_id, status, round_number)

    def run_graph(self, graph, run_id: uuid.UUID, status: RunStatus, round_number: int = 1) -> None:
        thread = str(run_id) if round_number == 1 else f"{run_id}:plan:{round_number}"
        config = {"configurable": {"thread_id": thread, "worker_id": self.worker_id}}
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
        from app.readiness import heartbeat
        def pulse():
            while True:
                try:
                    heartbeat(worker.worker_id)
                except Exception:
                    log.warning('Worker readiness heartbeat failed', exc_info=True)
                time.sleep(15)
        def poll_watches():
            from app.research_history import check_one_watch
            while True:
                try:
                    if check_one_watch():
                        continue
                except Exception:
                    log.exception("Scheduled price check failed")
                time.sleep(15)

        threading.Thread(target=pulse, daemon=True).start()
        threading.Thread(target=poll_watches, daemon=True).start()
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
