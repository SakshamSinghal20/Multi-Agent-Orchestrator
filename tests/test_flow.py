import uuid
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import graph as graph_module
from app.db import AuditEvent, InboxDelivery, Plan, Run, Step
from app.main import app as api_app
from app.schemas import Plan as PlanSchema
from app.tools import TOOLS, Call, InboxArgs
from app.worker import Worker, utcnow

api = TestClient(api_app)


def plan(goal=None, tools=None):
    return PlanSchema.model_validate({
        "summary": "Echo the message and send it to the local inbox.",
        "steps": [
            {"id": "s1", "purpose": "Echo hello", "tool": "text.echo", "args": {"text": "hello"}, "depends_on": []},
            {"id": "s2", "purpose": "Send hello", "tool": "inbox.send", "args": {"message": "hello"}, "depends_on": ["s1"]},
        ],
    })


@pytest.fixture(autouse=True)
def fake_llm_and_no_retry_wait(monkeypatch):
    monkeypatch.setattr(graph_module, "call_llm", plan)
    monkeypatch.setattr(graph_module, "RETRY_DELAY_SECONDS", 0)


def make_run(goal="Echo hello, then send hello to the local inbox"):
    response = api.post("/api/v1/runs", json={"goal": goal})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def run_json(run_id):
    return api.get(f"/api/v1/runs/{run_id}").json()


def decide(run_id, decision, expected_version=None):
    version = expected_version or run_json(run_id)["state_version"]
    return api.post(f"/api/v1/runs/{run_id}/decision", json={"decision": decision, "expected_version": version})


def deliveries(db, run_id):
    return db.scalar(select(func.count()).select_from(InboxDelivery).where(InboxDelivery.run_id == run_id))


def steps(db, run_id):
    return db.execute(select(Step).where(Step.run_id == run_id).order_by(Step.position)
                      .execution_options(populate_existing=True)).scalars().all()


def run_to_approval(worker=None):
    worker = worker or Worker()
    run_id = make_run()
    worker.tick(run_id)            # plan -> PLAN_READY
    assert decide(run_id, "confirm").status_code == 200
    worker.tick(run_id)            # echo runs, then the send waits -> AWAITING_APPROVAL
    return worker, run_id


def test_complete_run_pauses_twice_and_sends_once(db):
    before = db.scalar(select(func.count()).select_from(Run))
    first, second = make_run(), make_run()
    assert first != second
    assert db.scalar(select(func.count()).select_from(Run)) == before + 2

    # A fresh Worker opens a fresh checkpointer connection on every tick, so each resume is a "restart".
    run_id = first
    assert Worker().tick(run_id)
    assert run_json(run_id)["status"] == "PLAN_READY"
    assert len(api.get(f"/api/v1/runs/{run_id}/plan").json()["steps"]) == 2

    confirmed = decide(run_id, "confirm")
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "EXECUTING"
    assert decide(run_id, "confirm", expected_version=confirmed.json()["state_version"] - 1).status_code == 409

    assert Worker().tick(run_id)
    assert run_json(run_id)["status"] == "AWAITING_APPROVAL"
    echo, send = steps(db, run_id)
    assert (echo.status, echo.result, send.status) == ("COMPLETED", {"text": "hello"}, "AWAITING_APPROVAL")
    assert deliveries(db, run_id) == 0

    approved = decide(run_id, "approve")
    assert approved.status_code == 200
    assert decide(run_id, "approve", expected_version=approved.json()["state_version"] - 1).status_code == 409

    assert Worker().tick(run_id)
    assert run_json(run_id)["status"] == "COMPLETED"
    assert [s.status for s in steps(db, run_id)] == ["COMPLETED", "COMPLETED"]
    assert deliveries(db, run_id) == 1
    assert db.execute(select(AuditEvent.event_type).where(AuditEvent.run_id == run_id)
                      .order_by(AuditEvent.sequence)).scalars().all() == [
        "RUN_CREATED", "PLANNING_STARTED", "PLAN_SAVED", "PLAN_CONFIRMED", "STEP_COMPLETED",
        "APPROVAL_REQUESTED", "STEP_APPROVED", "STEP_COMPLETED", "RUN_COMPLETED",
    ]

    # Calling the tool again for the same step (a retry after a crash) delivers nothing new.
    send = steps(db, run_id)[1]
    TOOLS["inbox.send"].fn(InboxArgs(message="hello"), Call(run_id=run_id, step_id=send.id))
    assert deliveries(db, run_id) == 1


def test_rejecting_the_plan_or_the_step_prevents_delivery(db):
    worker = Worker()
    run_id = make_run("Prepare a message but do not send it")
    worker.tick(run_id)
    rejected = decide(run_id, "reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert worker.claim(run_id) is None  # rejected runs are never picked up again
    assert deliveries(db, run_id) == 0

    worker, run_id = run_to_approval(worker)
    rejected = decide(run_id, "reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert steps(db, run_id)[1].status == "REJECTED"
    assert deliveries(db, run_id) == 0


def test_decision_must_match_the_pause(db):
    worker = Worker()
    run_id = make_run()
    worker.tick(run_id)
    assert decide(run_id, "approve").status_code == 409  # PLAN_READY takes confirm/reject
    decide(run_id, "confirm")
    worker.tick(run_id)
    assert decide(run_id, "confirm").status_code == 409  # AWAITING_APPROVAL takes approve/reject


def test_failed_tool_call_is_retried_and_sends_once(db, monkeypatch):
    worker, run_id = run_to_approval()
    decide(run_id, "approve")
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
    assert calls == 2
    assert run_json(run_id)["status"] == "COMPLETED"
    assert deliveries(db, run_id) == 1
    assert steps(db, run_id)[1].attempts == 2


def test_tool_failing_every_attempt_fails_the_run(db, monkeypatch):
    worker, run_id = run_to_approval()
    decide(run_id, "approve")

    def always_down(args, call):
        raise ConnectionError("inbox is down")

    monkeypatch.setitem(TOOLS, "inbox.send", replace(TOOLS["inbox.send"], fn=always_down))
    worker.tick(run_id)
    saved = run_json(run_id)
    assert saved["status"] == "EXECUTION_FAILED"
    assert "inbox is down" in saved["error"]
    send = steps(db, run_id)[1]
    assert (send.status, send.attempts) == ("FAILED", graph_module.MAX_ATTEMPTS)


def test_planning_error_is_persisted(db, monkeypatch):
    def fail(goal, tools):
        raise ConnectionError("Ollama model missing or timed out")

    monkeypatch.setattr(graph_module, "call_llm", fail)
    run_id = make_run()
    Worker().tick(run_id)
    saved = run_json(run_id)
    assert saved["status"] == "PLANNING_FAILED"
    assert "Ollama" in saved["error"]
    assert db.scalar(select(func.count()).select_from(Plan).where(Plan.run_id == run_id)) == 0


def test_expired_lease_is_reclaimed(db):
    run_id = make_run()
    first = Worker("first")
    assert first.claim(run_id) == run_id
    saved = db.get(Run, run_id)
    saved.lease_until = utcnow() - timedelta(seconds=1)
    db.commit()
    second = Worker("second")
    assert second.claim(run_id) == run_id
    first.release(run_id)  # no effect: the lease isn't first's any more
    assert db.get(Run, run_id, populate_existing=True).lease_owner == "second"
    second.process(run_id)
    second.release(run_id)
    assert run_json(run_id)["status"] == "PLAN_READY"
