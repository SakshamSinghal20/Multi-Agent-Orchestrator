import uuid
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import graph
from app.db import AuditEvent
from app.main import app
from app.schemas import Plan, PlanStep
from app.worker import Worker


def test_worker_persists_nonnegative_metrics_without_changing_state(db, monkeypatch):
    monkeypatch.setattr(graph, "call_llm", lambda *a: Plan(summary="Research", steps=[
        PlanStep(id="s1", purpose="Search", tool="agent.research", args={"query": "headphones"})]))
    client = TestClient(app)
    run = client.post("/api/v1/runs", json={"goal": "Find headphones. Do not email."}).json()
    Worker().tick(uuid.UUID(run["id"]))
    metrics = db.execute(select(AuditEvent).where(AuditEvent.run_id == uuid.UUID(run["id"]),
                                               AuditEvent.event_type == "WORKER_METRICS")).scalar_one()
    assert metrics.payload["wall_seconds"] >= 0
    assert metrics.payload["worker_pickup_seconds"] >= 0
    assert metrics.payload["metrics"]["operations"]["planning"]["calls"] == 1
    assert client.get(f"/api/v1/runs/{run['id']}").json()["status"] == "PLAN_READY"
    assert client.get(f"/api/v1/runs/{run['id']}/metrics").json()["available"] is True


def test_worker_failure_still_records_timing_and_keeps_recoverable_lease(db):
    import pytest
    from app.db import Run
    class BrokenGraph:
        def invoke(self, *args):
            raise RuntimeError("fixture crash")
    client = TestClient(app)
    run_id = uuid.UUID(client.post("/api/v1/runs", json={"goal": "Find headphones. Do not email."}).json()["id"])
    worker = Worker(graph=BrokenGraph())
    with pytest.raises(RuntimeError, match="fixture crash"):
        worker.tick(run_id)
    event = db.execute(select(AuditEvent).where(AuditEvent.run_id == run_id,
                                              AuditEvent.event_type == "WORKER_METRICS")).scalar_one()
    assert event.payload["metrics"]["operations"]["worker"]["errors"] == 1
    assert db.get(Run, run_id).lease_owner == worker.worker_id
