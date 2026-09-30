"""Leases runs that need planning and drives them through the graph. Run with: python -m app.worker"""

import logging
import os
import socket
import time
import uuid

from sqlalchemy import text, update
from sqlalchemy.orm import Session

from app.config import settings
from app.db import Run, SessionLocal
from app.graph import build_graph, open_checkpointer

log = logging.getLogger("worker")
WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"


def claim(db: Session) -> uuid.UUID | None:
    """Lease the oldest run that needs planning. SKIP LOCKED + the lease keep two workers off the same run.
    PLANNING is included so a run whose worker died mid-plan is picked up again once its lease expires."""
    # ponytail: fixed 5-minute lease, no heartbeat, no LLM timeout. A plan slower than the lease can be started
    # twice; expected_version makes the second one fail with StaleVersion. Add a heartbeat if planning gets slow.
    run_id = db.execute(text("""
        UPDATE runs SET lease_owner = :me, lease_until = now() + interval '5 minutes'
        WHERE id = (
            SELECT id FROM runs
            WHERE status IN ('CREATED', 'PLANNING') AND (lease_until IS NULL OR lease_until < now())
            ORDER BY created_at
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )
        RETURNING id
    """), {"me": WORKER_ID}).scalar_one_or_none()
    db.commit()
    return run_id


def process(graph, run_id: uuid.UUID) -> None:
    graph.invoke({"run_id": str(run_id)}, {"configurable": {"thread_id": str(run_id)}})
    # Released only on success. After an error the lease stays, so the retry waits for it to expire.
    with SessionLocal() as db:
        db.execute(update(Run).where(Run.id == run_id, Run.lease_owner == WORKER_ID)
                   .values(lease_owner=None, lease_until=None))
        db.commit()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    with open_checkpointer() as checkpointer:
        checkpointer.setup()  # creates/updates LangGraph's checkpoint tables; idempotent
        graph = build_graph(checkpointer)
        log.info("worker %s up, model %s", WORKER_ID, settings.llm_model)
        while True:
            with SessionLocal() as db:
                run_id = claim(db)
            if run_id is None:
                time.sleep(1)
                continue
            log.info("run %s: planning", run_id)
            try:
                process(graph, run_id)
            except Exception:
                log.exception("run %s: worker error; it will be retried when the lease expires", run_id)


if __name__ == "__main__":
    main()
