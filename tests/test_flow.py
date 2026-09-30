import uuid
from dataclasses import replace
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import Approval, AuditEvent, InboxDelivery, Plan, Run, Step
from app.main import app as api_app
from app.schemas import Plan as PlanSchema
from app.tools import TOOLS, Call, InboxArgs
from app.worker import MAX_ATTEMPTS, Worker, utcnow

api = TestClient(api_app)


def plan(goal=None):
    return PlanSchema.model_validate({
        "summary": "Echo the message and send it to the local inbox.",
        "steps": [
            {"id": "s1", "purpose": "Echo hello", "tool": "text.echo", "args": {"text": "hello"}, "depends_on": []},
            {"id": "s2", "purpose": "Send hello", "tool": "inbox.send", "args": {"message": "hello"}, "depends_on": ["s1"]},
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
    monkeypatch.setattr("app.graph.call_llm", plan)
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
    send_step = db.execute(select(Step).where(Step.run_id == uuid.UUID(run_id), Step.tool == "inbox.send")).scalar_one()
    repeat = TOOLS["inbox.send"].fn(InboxArgs(message="hello"), Call(run_id=uuid.UUID(run_id), step_id=send_step.id))
    assert repeat.delivery_key == str(send_step.id)
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == uuid.UUID(run_id))) == 1


def test_rejecting_plan_or_send_prevents_delivery(db, monkeypatch):
    monkeypatch.setattr("app.graph.call_llm", plan)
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


def run_to_approved_send(monkeypatch):
    monkeypatch.setattr("app.graph.call_llm", plan)
    worker = Worker()
    run = make_run()
    run_id = uuid.UUID(run["id"])
    worker.tick(run_id)
    confirm(run["id"])
    worker.tick(run_id)  # echo
    worker.tick(run_id)  # approval requested
    approval = api.get(f"/api/v1/runs/{run['id']}/approvals").json()[0]
    approve(run["id"], approval["id"])
    return worker, run_id


def test_failed_tool_call_is_retried_and_sends_once(db, monkeypatch):
    worker, run_id = run_to_approved_send(monkeypatch)
    real = TOOLS["inbox.send"]
    calls = 0

    def delivered_then_lost_reply(args, call):
        nonlocal calls
        calls += 1
        result = real.fn(args, call)
        if calls == 1:
            raise TimeoutError("reply lost")
        return result

    monkeypatch.setitem(TOOLS, "inbox.send", replace(real, fn=delivered_then_lost_reply))
    worker.tick(run_id)
    assert api.get(f"/api/v1/runs/{run_id}").json()["status"] == "EXECUTING"
    worker.tick(run_id)
    assert calls == 2
    assert api.get(f"/api/v1/runs/{run_id}").json()["status"] == "COMPLETED"
    assert db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == run_id)) == 1


def test_tool_failing_every_attempt_fails_the_run(db, monkeypatch):
    worker, run_id = run_to_approved_send(monkeypatch)

    def always_down(args, call):
        raise ConnectionError("inbox is down")

    monkeypatch.setitem(TOOLS, "inbox.send", replace(TOOLS["inbox.send"], fn=always_down))
    for _ in range(MAX_ATTEMPTS):
        worker.tick(run_id)
    saved = api.get(f"/api/v1/runs/{run_id}").json()
    assert saved["status"] == "EXECUTION_FAILED"
    assert "inbox is down" in saved["error"]
    step = db.execute(select(Step).where(Step.run_id == run_id, Step.tool == "inbox.send")).scalar_one()
    assert (step.status, step.attempts) == ("FAILED", MAX_ATTEMPTS)


def test_planning_error_is_persisted(db, monkeypatch):
    def fail(goal):
        raise ConnectionError("Ollama model missing or timed out")

    monkeypatch.setattr("app.graph.call_llm", fail)
    run = make_run()
    Worker().tick(uuid.UUID(run["id"]))
    saved = api.get(f"/api/v1/runs/{run['id']}").json()
    assert saved["status"] == "PLANNING_FAILED"
    assert "Ollama" in saved["error"]
    assert db.scalar(select(func.count()).select_from(Plan).where(Plan.run_id == uuid.UUID(run["id"]))) == 0


def test_expired_lease_is_reclaimed(db, monkeypatch):
    monkeypatch.setattr("app.graph.call_llm", plan)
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
