import uuid
from datetime import timedelta

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import Approval, AuditEvent, InboxDelivery, Outbox, Plan, Run, Step
from app.inbox import app as inbox_app
from app.main import app as api_app
from app.planner import PlanningError
from app.schemas import PlanDraft
from app.worker import Worker, utcnow

api = TestClient(api_app)
inbox = TestClient(inbox_app)


def draft():
    return PlanDraft.model_validate({
        "summary": "Echo the message and send it to the local inbox.",
        "steps": [
            {"summary": "Echo hello", "tool": "text.echo", "arguments": {"text": "hello"}},
            {"summary": "Send hello", "tool": "inbox.send", "arguments": {"message": "hello"}},
        ],
    })


def make_run(goal="Echo hello, then send hello to the local inbox"):
    response = api.post("/api/v1/runs", json={"goal": goal})
    assert response.status_code == 201, response.text
    return response.json()


def confirm(run_id):
    run = api.get(f"/api/v1/runs/{run_id}").json()
    response = api.post(f"/api/v1/runs/{run_id}/decision", json={
        "decision": "confirm", "expected_version": run["state_version"],
    })
    assert response.status_code == 200, response.text
    return response.json()


def approve(run_id, approval_id):
    run = api.get(f"/api/v1/runs/{run_id}").json()
    response = api.post(f"/api/v1/runs/{run_id}/approvals/{approval_id}/decision", json={
        "decision": "approve", "expected_version": run["state_version"],
    })
    assert response.status_code == 200, response.text


def test_complete_run_is_saved_and_sent_once(db, monkeypatch):
    monkeypatch.setattr("app.planner.make_plan", lambda goal, registry: draft())
    monkeypatch.setattr("app.worker.httpx.post", lambda url, json, timeout: inbox.post("/deliveries", json=json))
    before = db.scalar(select(func.count()).select_from(Run))
    first = make_run()
    second = make_run()
    assert first["id"] != second["id"]
    assert db.scalar(select(func.count()).select_from(Run)) == before + 2
    for run_id in (first["id"], second["id"]):
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.run_id == uuid.UUID(run_id))) == 1

    worker = Worker()
    run_id = first["id"]
    target = uuid.UUID(run_id)
    assert worker.tick(target)
    plan_response = api.get(f"/api/v1/runs/{run_id}/plan")
    assert plan_response.status_code == 200
    assert len(plan_response.json()["steps"]) == 2
    assert api.get(f"/api/v1/runs/{run_id}").json()["status"] == "PLAN_READY"
    confirmed = confirm(run_id)
    assert api.post(f"/api/v1/runs/{run_id}/decision", json={
        "decision": "confirm", "expected_version": confirmed["state_version"] - 1,
    }).status_code == 409
    assert worker.tick(target)  # echo
    assert worker.tick(target)  # approval row, before any send
    approvals = api.get(f"/api/v1/runs/{run_id}/approvals").json()
    assert len(approvals) == 1 and approvals[0]["payload"] == {"message": "hello"}
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run_id))) == 0
    approve(run_id, approvals[0]["id"])
    assert api.post(f"/api/v1/runs/{run_id}/approvals/{approvals[0]['id']}/decision", json={
        "decision": "approve", "expected_version": confirmed["state_version"],
    }).status_code == 409
    assert worker.tick(target)
    assert api.get(f"/api/v1/runs/{run_id}").json()["status"] == "COMPLETED"
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run_id))) == 1
    assert [s.status for s in db.execute(select(Step).where(Step.run_id == uuid.UUID(run_id)).order_by(Step.position)).scalars()] == ["COMPLETED", "COMPLETED"]
    outbox = db.execute(select(Outbox).where(Outbox.run_id == uuid.UUID(run_id))).scalar_one()
    assert outbox.status == "DELIVERED"
    duplicate = inbox.post("/deliveries", json={
        "delivery_key": str(outbox.delivery_key), "run_id": run_id, "message": "hello",
    })
    assert duplicate.status_code == 200
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run_id))) == 1


def test_rejecting_plan_or_send_prevents_delivery(db, monkeypatch):
    monkeypatch.setattr("app.planner.make_plan", lambda goal, registry: draft())
    worker = Worker()
    run = make_run("Prepare a message but do not send it")
    worker.tick(uuid.UUID(run["id"]))
    ready = api.get(f"/api/v1/runs/{run['id']}").json()
    rejected = api.post(f"/api/v1/runs/{run['id']}/decision", json={
        "decision": "reject", "expected_version": ready["state_version"],
    })
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run["id"]))) == 0

    run = make_run()
    worker.tick(uuid.UUID(run["id"]))
    confirm(run["id"])
    worker.tick(uuid.UUID(run["id"]))
    worker.tick(uuid.UUID(run["id"]))
    approval = api.get(f"/api/v1/runs/{run['id']}/approvals").json()[0]
    waiting = api.get(f"/api/v1/runs/{run['id']}").json()
    rejected = api.post(f"/api/v1/runs/{run['id']}/approvals/{approval['id']}/decision", json={
        "decision": "reject", "expected_version": waiting["state_version"],
    })
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert db.get(Approval, uuid.UUID(approval["id"])).status == "REJECTED"
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run["id"]))) == 0


def test_timeout_after_acceptance_retries_same_delivery_key(db, monkeypatch):
    monkeypatch.setattr("app.planner.make_plan", lambda goal, registry: draft())
    worker = Worker()
    run = make_run()
    worker.tick(uuid.UUID(run["id"]))
    confirm(run["id"])
    worker.tick(uuid.UUID(run["id"]))
    worker.tick(uuid.UUID(run["id"]))
    approval = api.get(f"/api/v1/runs/{run['id']}/approvals").json()[0]
    approve(run["id"], approval["id"])
    calls = 0

    def flaky_post(url, json, timeout):
        nonlocal calls
        calls += 1
        response = inbox.post("/deliveries", json=json)
        if calls == 1:
            raise httpx.ReadTimeout("reply lost")
        return response

    monkeypatch.setattr("app.worker.httpx.post", flaky_post)
    worker.tick(uuid.UUID(run["id"]))
    assert api.get(f"/api/v1/runs/{run['id']}").json()["status"] == "EXECUTING"
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run["id"]))) == 1
    outbox = db.execute(select(Outbox).where(Outbox.run_id == uuid.UUID(run["id"]))).scalar_one()
    outbox.next_attempt_at = utcnow() - timedelta(seconds=1)
    db.commit()
    worker.tick(uuid.UUID(run["id"]))
    assert calls == 2
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run["id"]))) == 1
    assert api.get(f"/api/v1/runs/{run['id']}").json()["status"] == "COMPLETED"


def test_planning_error_is_persisted(db, monkeypatch):
    def fail(goal, registry):
        raise PlanningError("Ollama model missing or timed out")

    monkeypatch.setattr("app.planner.make_plan", fail)
    run = make_run()
    Worker().tick(uuid.UUID(run["id"]))
    saved = api.get(f"/api/v1/runs/{run['id']}").json()
    assert saved["status"] == "PLANNING_FAILED"
    assert "Ollama" in saved["error"]
    assert db.scalar(select(func.count()).select_from(Plan).where(Plan.run_id == uuid.UUID(run["id"]))) == 0


def test_expired_lease_is_reclaimed(db, monkeypatch):
    monkeypatch.setattr("app.planner.make_plan", lambda goal, registry: draft())
    run = make_run()
    first = Worker("first")
    assert first.claim(uuid.UUID(run["id"])) == uuid.UUID(run["id"])
    saved = db.get(Run, uuid.UUID(run["id"]))
    saved.lease_expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    second = Worker("second")
    assert second.claim(uuid.UUID(run["id"])) == uuid.UUID(run["id"])
    first.release(uuid.UUID(run["id"]))
    assert db.get(Run, uuid.UUID(run["id"]), populate_existing=True).lease_owner == "second"
    second.process(uuid.UUID(run["id"]))
    second.release(uuid.UUID(run["id"]))
    assert api.get(f"/api/v1/runs/{run['id']}").json()["status"] == "PLAN_READY"
