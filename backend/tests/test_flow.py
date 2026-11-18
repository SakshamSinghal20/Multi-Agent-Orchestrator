import time
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import agents, graph as graph_module, stores, tools as tools_module, web
from app.db import AuditEvent, Notification, Plan, Run, Step
from app.main import app as api_app
from app.schemas import Plan as PlanSchema
from app.tools import TOOLS, Call, EmailArgs
from app import worker as worker_module
from app.worker import Worker, utcnow

api = TestClient(api_app)
FIXTURES = Path(__file__).parent / "fixtures"
GOAL = "I want Sony WH-1000XM5 headphones; find the best deal and email me"
TEAM = ["agent.research", "agent.price", "agent.specs", "agent.review", "agent.critic", "agent.decision"]


def plan(goal=None, tools=None, requirements=None, conversation=""):
    after = {"agent.research": [], "agent.specs": ["s2"], "agent.review": ["s2"],
             "agent.critic": ["s2", "s3", "s4"], "agent.decision": ["s5"]}
    return PlanSchema.model_validate({
        "summary": "Research the headphones, decide, and email the recommendation.",
        "steps": [{"id": f"s{i}", "purpose": tool, "tool": tool, "args": {"query": "Sony WH-1000XM5"} if i == 1 else {},
                   "depends_on": after.get(tool, ["s1"])} for i, tool in enumerate(TEAM, 1)]
                 + [{"id": "s7", "purpose": "Email the recommendation", "tool": "notify.email",
                     "args": {"subject": "Sony WH-1000XM5: the pick"}, "depends_on": ["s6"]}],
    })


def fake_llm(schema, system, human):
    """The team's LLM calls, answered by schema: nothing the same elsewhere, no specs or reviews found, one issue
    (and one for a product that isn't on the shortlist), and the second product picked."""
    return {
        tools_module.SameListings: lambda: schema(listings=[]),
        agents.FoundSpecs: lambda: schema(specs=[]),
        agents.FoundReview: lambda: schema(pros=[], cons=[]),
        agents.FoundIssues: lambda: schema(issues=[agents.FoundIssue(product=1, severity="medium", issue="No reviews found"),
                                                   agents.FoundIssue(product=99, severity="high", issue="Not on the list")]),
        agents.FoundDecision: lambda: schema(pick=agents.FoundChoice(product=2, why="Best rated for the money"),
                                             runners_up=[agents.FoundChoice(product=1, why="Cheaper"),
                                                         agents.FoundChoice(product=2, why="Same as the pick")],
                                             caveats=["Reviews weren't found"]),
    }[schema]()


class FakeSMTP:
    """Stands in for smtplib.SMTP: records what was sent."""
    sent: list = []

    def __init__(self, host, port, timeout):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def send_message(self, message):
        FakeSMTP.sent.append(message)


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setattr(graph_module, "call_llm", plan)
    monkeypatch.setattr(graph_module, "RETRY_DELAY_SECONDS", 0)
    # Each store answers with its saved search page instead of the network.
    monkeypatch.setattr(stores, "fetch_http", lambda url: (FIXTURES / f"{store_of(url)}.html").read_text(encoding="utf-8"))
    monkeypatch.setattr(stores, "fetch_browser", lambda url: (FIXTURES / f"{store_of(url)}.html").read_text(encoding="utf-8"))
    monkeypatch.setattr(tools_module.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(agents, "ask_llm", fake_llm)
    # Specs and review read the web: nothing there.
    monkeypatch.setattr(web, "search", lambda query, n: [])
    monkeypatch.setattr(web, "page_text", lambda url, limit, focus: "")
    FakeSMTP.sent = []


def store_of(url):
    return next(name for name in stores.STORES if name in url)


def make_run(goal=GOAL):
    response = api.post("/api/v1/runs", json={"goal": goal})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def run_json(run_id):
    return api.get(f"/api/v1/runs/{run_id}").json()


def decide(run_id, decision, expected_version=None):
    version = expected_version or run_json(run_id)["state_version"]
    return api.post(f"/api/v1/runs/{run_id}/decision", json={"decision": decision, "expected_version": version})


def emails(db, run_id):
    return db.scalar(select(func.count()).select_from(Notification)
                     .where(Notification.run_id == run_id, Notification.sent_at.is_not(None)))


def steps(db, run_id):
    return db.execute(select(Step).where(Step.run_id == run_id).order_by(Step.position)
                      .execution_options(populate_existing=True)).scalars().all()


def run_to_approval(worker=None):
    worker = worker or Worker()
    run_id = make_run()
    worker.tick(run_id)            # plan -> PLAN_READY
    assert decide(run_id, "confirm").status_code == 200
    worker.tick(run_id)            # the six agents run, then the email waits -> AWAITING_APPROVAL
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
    saved_plan = api.get(f"/api/v1/runs/{run_id}/plan").json()
    assert len(saved_plan["steps"]) == 7
    assert saved_plan["requirements"]["category"] == "headphones"

    confirmed = decide(run_id, "confirm")
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "EXECUTING"
    assert decide(run_id, "confirm", expected_version=confirmed.json()["state_version"] - 1).status_code == 409

    assert Worker().tick(run_id)
    assert run_json(run_id)["status"] == "AWAITING_APPROVAL"
    *agent_steps, send = steps(db, run_id)
    assert [s.status for s in agent_steps] == ["COMPLETED"] * 6 and send.status == "AWAITING_APPROVAL"
    research, price, specs, review, critic, decision = (s.result for s in agent_steps)
    candidates = research["candidates"]
    assert 1 < len(candidates) <= 5 and {c["store"] for c in candidates} <= set(stores.STORES)
    # price got the shortlist: one price per candidate, never dearer than the candidate's own offer.
    assert [p["name"] for p in price["prices"]] == [c["name"] for c in candidates]
    assert all(p["cheapest"]["price_inr"] <= c["price_inr"] for p, c in zip(price["prices"], candidates))
    # Nothing on the web: every spec is unknown and no review points; the store rating still comes through.
    assert {s["value"] for p in specs["products"] for s in p["specs"]} == {"unknown"}
    assert review["products"][0]["rating"] == candidates[0]["rating"]
    # The critic's issue for a product that isn't on the shortlist is dropped; the decision names real products.
    assert critic["issues"] == [{"product": candidates[0]["name"], "severity": "medium", "issue": "No reviews found"}]
    assert decision["pick"]["name"] == candidates[1]["name"] and decision["issues"] == critic["issues"]
    assert [c["name"] for c in decision["runners_up"]] == [candidates[0]["name"]]
    approval = db.execute(select(AuditEvent).where(AuditEvent.run_id == run_id,
                                                   AuditEvent.event_type == "APPROVAL_REQUESTED")).scalar_one()
    # The operator sees what the email is built from: everything upstream of the email step.
    shown = {k: v for k, v in approval.payload["input"].items() if k != "_steps"}
    assert shown == dict(zip(TEAM, (research, price, specs, review, critic, decision)))
    assert [s["tool"] for s in approval.payload["input"]["_steps"]] == TEAM  # every upstream step, in plan order
    assert emails(db, run_id) == 0

    approved = decide(run_id, "approve")
    assert approved.status_code == 200
    assert decide(run_id, "approve", expected_version=approved.json()["state_version"] - 1).status_code == 409

    assert Worker().tick(run_id)
    assert run_json(run_id)["status"] == "COMPLETED"
    assert [s.status for s in steps(db, run_id)] == ["COMPLETED"] * 7
    assert emails(db, run_id) == 1 and len(FakeSMTP.sent) == 1
    assert FakeSMTP.sent[0]["Subject"] == "Sony WH-1000XM5: the pick"
    body = FakeSMTP.sent[0].get_content()
    assert decision["pick"]["url"] in body and f"Why: {decision['pick']['why']}" in body and "[medium] No reviews found" in body
    # Timing events are additive; preserve the exact state/approval event sequence.
    assert db.execute(select(AuditEvent.event_type).where(AuditEvent.run_id == run_id,
                      AuditEvent.event_type != "WORKER_METRICS")
                      .order_by(AuditEvent.sequence)).scalars().all() == [
        "RUN_CREATED", "PLANNING_STARTED", "PLAN_SAVED", "PLAN_CONFIRMED", *["STEP_COMPLETED"] * 6,
        "APPROVAL_REQUESTED", "STEP_APPROVED", "STEP_COMPLETED", "RUN_COMPLETED",
    ]

    # Calling the tool again for the same step (a retry after a crash) sends nothing new.
    send = steps(db, run_id)[-1]
    TOOLS["notify.email"].fn(EmailArgs(subject="again"), Call(run_id=run_id, step_id=send.id, input={"agent.decision": decision}))
    assert emails(db, run_id) == 1 and len(FakeSMTP.sent) == 1


def test_rejecting_the_plan_or_the_step_sends_nothing(db):
    worker = Worker()
    run_id = make_run("Prepare a message but do not send it")
    worker.tick(run_id)
    rejected = decide(run_id, "reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert worker.claim(run_id) is None  # rejected runs are never picked up again
    assert emails(db, run_id) == 0

    worker, run_id = run_to_approval(worker)
    rejected = decide(run_id, "reject")
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    assert steps(db, run_id)[-1].status == "REJECTED"
    assert emails(db, run_id) == 0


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
    real = TOOLS["notify.email"]
    calls = 0

    def delivered_then_lost_reply(args, call):
        nonlocal calls
        calls += 1
        result = real.fn(args, call)
        if calls == 1:
            raise TimeoutError("reply lost")
        return result

    monkeypatch.setitem(TOOLS, "notify.email", replace(real, fn=delivered_then_lost_reply))
    worker.tick(run_id)
    assert calls == 2
    assert run_json(run_id)["status"] == "COMPLETED"
    assert emails(db, run_id) == 1 and len(FakeSMTP.sent) == 1
    assert steps(db, run_id)[-1].attempts == 2


def test_tool_failing_every_attempt_fails_the_run(db, monkeypatch):
    worker, run_id = run_to_approval()
    decide(run_id, "approve")

    def always_down(args, call):
        raise ConnectionError("mail server is down")

    monkeypatch.setitem(TOOLS, "notify.email", replace(TOOLS["notify.email"], fn=always_down))
    worker.tick(run_id)
    saved = run_json(run_id)
    assert saved["status"] == "EXECUTION_FAILED"
    assert "mail server is down" in saved["error"]
    send = steps(db, run_id)[-1]
    assert (send.status, send.attempts) == ("FAILED", graph_module.MAX_ATTEMPTS)


def test_planning_error_is_persisted(db, monkeypatch):
    def fail(goal, tools, requirements, conversation=""):
        raise ConnectionError("Ollama model missing or timed out")

    monkeypatch.setattr(graph_module, "call_llm", fail)
    run_id = make_run()
    Worker().tick(run_id)
    saved = run_json(run_id)
    assert saved["status"] == "PLANNING_FAILED"
    assert "Ollama" in saved["error"]
    assert db.scalar(select(func.count()).select_from(Plan).where(Plan.run_id == run_id)) == 0


def test_no_email_goal_finishes_at_the_decision_even_if_model_adds_email(db):
    run_id = make_run(GOAL + ". Compare here and do not email.")
    Worker().tick(run_id)
    saved = api.get(f"/api/v1/runs/{run_id}/plan").json()
    assert saved["steps"][-1]["tool"] == "agent.decision"
    decide(run_id, "confirm")
    Worker().tick(run_id)
    assert run_json(run_id)["status"] == "COMPLETED"
    assert len(FakeSMTP.sent) == emails(db, run_id) == 0


def test_smtp_acceptance_with_lost_ack_is_not_sent_again(db, monkeypatch):
    class AcceptedThenLost(FakeSMTP):
        def send_message(self, message):
            super().send_message(message)
            raise TimeoutError("SMTP reply lost after acceptance")
    monkeypatch.setattr(tools_module.smtplib, "SMTP", AcceptedThenLost)
    worker, run_id = run_to_approval()
    decide(run_id, "approve")
    worker.tick(run_id)
    send = steps(db, run_id)[-1]
    assert len(FakeSMTP.sent) == 1
    assert (send.status, send.attempts) == ("FAILED", 1)
    assert "delivery is uncertain" in run_json(run_id)["error"].lower()
    # A fresh tool invocation after a restart must also refuse to resend.
    with pytest.raises(RuntimeError, match="(?i)delivery is uncertain"):
        TOOLS["notify.email"].fn(EmailArgs(subject="retry"), Call(
            run_id=run_id, step_id=send.id, input={"agent.decision": steps(db, run_id)[-2].result}))
    assert len(FakeSMTP.sent) == 1


def test_literal_one_rupee_budget_never_executes_an_over_budget_recommendation(db):
    run_id = make_run("Find headphones under INR 1. Do not email.")
    Worker().tick(run_id)
    saved = api.get(f"/api/v1/runs/{run_id}/plan").json()
    assert saved["requirements"]["budget_inr"] == 1
    assert all(s["tool"] != "notify.email" for s in saved["steps"])
    decide(run_id, "confirm")
    Worker().tick(run_id)
    assert run_json(run_id)["status"] == "EXECUTION_FAILED"
    assert "budget of ₹1" in run_json(run_id)["error"]
    assert steps(db, run_id)[0].result is None and not FakeSMTP.sent


def test_smtp_connection_failure_before_delivery_can_retry(db, monkeypatch):
    calls = 0
    def connect(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("mail server temporarily down")
        return FakeSMTP(*args, **kwargs)
    monkeypatch.setattr(tools_module.smtplib, "SMTP", connect)
    worker, run_id = run_to_approval()
    decide(run_id, "approve")
    worker.tick(run_id)
    assert run_json(run_id)["status"] == "COMPLETED"
    assert steps(db, run_id)[-1].attempts == 2 and len(FakeSMTP.sent) == 1


def test_smtp_quit_failure_after_acceptance_does_not_duplicate(db, monkeypatch):
    class LostQuit(FakeSMTP):
        def __exit__(self, *exc):
            raise TimeoutError("QUIT reply lost")
    monkeypatch.setattr(tools_module.smtplib, "SMTP", LostQuit)
    worker, run_id = run_to_approval()
    decide(run_id, "approve")
    worker.tick(run_id)
    assert run_json(run_id)["status"] == "COMPLETED"
    assert steps(db, run_id)[-1].attempts == 2 and len(FakeSMTP.sent) == 1


def test_crash_after_reservation_requires_reconciliation_instead_of_resend(db, monkeypatch):
    class CrashBeforeSend(FakeSMTP):
        def send_message(self, message):
            raise KeyboardInterrupt("Simulated process crash after reservation")
    monkeypatch.setattr(tools_module.smtplib, "SMTP", CrashBeforeSend)
    _, run_id = run_to_approval()
    send = steps(db, run_id)[-1]
    call = Call(run_id=run_id, step_id=send.id, input={"agent.decision": steps(db, run_id)[-2].result})
    with pytest.raises(KeyboardInterrupt):
        TOOLS["notify.email"].fn(EmailArgs(subject="Reserved delivery"), call)
    monkeypatch.setattr(tools_module.smtplib, "SMTP", FakeSMTP)
    with pytest.raises(tools_module.DeliveryUncertain, match="delivery is uncertain"):
        TOOLS["notify.email"].fn(EmailArgs(subject="After restart"), call)
    assert not FakeSMTP.sent and emails(db, run_id) == 0


def test_competing_email_calls_reserve_only_one_delivery(db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier = Barrier(2)
    class Simultaneous(FakeSMTP):
        def __enter__(self):
            barrier.wait(timeout=10)
            return self
    monkeypatch.setattr(tools_module.smtplib, "SMTP", Simultaneous)
    _, run_id = run_to_approval()
    send = steps(db, run_id)[-1]
    call = Call(run_id=run_id, step_id=send.id, input={"agent.decision": steps(db, run_id)[-2].result})
    def deliver():
        try:
            return TOOLS["notify.email"].fn(EmailArgs(subject="Concurrent send"), call)
        except tools_module.DeliveryUncertain:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: deliver(), range(2)))
    assert any(results) and len(FakeSMTP.sent) == emails(db, run_id) == 1


def test_old_email_plan_is_blocked_by_current_goal_before_approval(db):
    run_id = make_run()
    Worker().tick(run_id)
    # Simulate a plan saved by the older planner for a goal that opted out.
    run = db.get(Run, run_id)
    run.goal = "Compare these headphones here. Do not email."
    db.commit()
    decide(run_id, "confirm")
    Worker().tick(run_id)
    assert run_json(run_id)["status"] == "EXECUTION_FAILED"
    assert "Email is disabled" in run_json(run_id)["error"]
    assert steps(db, run_id)[-1].status == "FAILED" and not FakeSMTP.sent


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


def test_a_lost_lease_stops_the_step_and_the_next_worker_finishes_it(db, monkeypatch):
    run_id = make_run()
    Worker().tick(run_id)
    decide(run_id, "confirm")
    real = TOOLS["agent.research"]
    calls = 0

    def slow_research(args, call):
        """The first call outlives the lease: another worker has taken the run by the time it returns."""
        nonlocal calls
        calls += 1
        if calls == 1:
            from app.db import SessionLocal
            with SessionLocal() as other:
                taken = other.get(Run, run_id)
                taken.lease_owner, taken.lease_until = "someone-else", utcnow() - timedelta(seconds=1)
                other.commit()
        return real.fn(args, call)

    monkeypatch.setitem(TOOLS, "agent.research", replace(real, fn=slow_research))
    with pytest.raises(graph_module.LeaseLost):
        Worker("first").tick(run_id)
    assert {s.status for s in steps(db, run_id)} == {"PENDING"}  # nothing written, no spinning
    assert Worker("second").tick(run_id)
    assert run_json(run_id)["status"] == "AWAITING_APPROVAL" and calls == 2


def test_the_lease_is_renewed_while_a_long_step_runs(db, monkeypatch):
    monkeypatch.setattr(worker_module, "LEASE_SECONDS", 0.3)
    run_id = make_run()
    Worker().tick(run_id)
    decide(run_id, "confirm")
    real = TOOLS["agent.research"]

    def slow_research(args, call):
        time.sleep(1)  # three lease lengths
        return real.fn(args, call)

    monkeypatch.setitem(TOOLS, "agent.research", replace(real, fn=slow_research))
    assert Worker().tick(run_id)
    assert run_json(run_id)["status"] == "AWAITING_APPROVAL"


def test_full_research_preserves_evidence_through_api_checkpoint_and_decision(monkeypatch):
    import re
    from app.schemas import Criterion, Requirements

    monkeypatch.setattr(graph_module, "extract_requirements", lambda goal: Requirements(
        category="headphones", budget_inr=None, uses=[], must_haves=[], criteria=[
            Criterion(name="Battery Life", target="Long battery life", why="Travel", source_url="https://guide.example/")]))
    monkeypatch.setattr(web, "page_text", lambda *a, **kw: "Battery life: 30 hours with ANC on. Reviews: Comfortable for travel.")

    def evidence_llm(schema, system, human):
        if schema is agents.FoundSpecs:
            source = re.search(r"Source (https?://\S+):\n", human)[1]
            return schema(specs=[agents.Spec(criterion="Battery Life", value="30 hours with ANC on", source_url=source)])
        if schema is agents.FoundReview:
            source = re.search(r"Source (https?://\S+):\n", human)[1]
            return schema(pros=[agents.Point(point="Comfortable for travel", source_url=source)], cons=[])
        return fake_llm(schema, system, human)

    monkeypatch.setattr(agents, "ask_llm", evidence_llm)
    worker, run_id = run_to_approval()
    assert run_json(run_id)["status"] == "AWAITING_APPROVAL"
    plan_data = api.get(f"/api/v1/runs/{run_id}/plan").json()
    results = {s["tool"]: s["result"] for s in plan_data["steps"]}
    choice = results["agent.decision"]["pick"]
    assert choice["product_id"] and choice["observed_at"]
    assert choice["evidence"] and "30 hours with ANC on" in choice["why"]
    for e in choice["evidence"]:
        assert e["retrieved_at"].endswith("Z")
        assert e["product_id"] == choice["product_id"]
        assert e["evidence_quote"] in e["source_text"]
    # Another worker can still resume the approval checkpoint and finish normally.
    assert decide(run_id, "approve").status_code == 200
    Worker().tick(run_id)
    assert run_json(run_id)["status"] == "COMPLETED"


def test_evaluator_drives_real_api_and_worker_with_fixture_research(tmp_path):
    from app.evaluate import run_case, export_reports

    class LocalClient:
        def post(self, *args, **kwargs):
            return api.post(*args, **kwargs)

        def get(self, path):
            if path.count("/") == 4:
                Worker().tick(uuid.UUID(path.rsplit("/", 1)[1]))
            return api.get(path)

    case = {"id": "fixture-headphones", "goal": "Find Sony WH-1000XM5 headphones under INR 35000. Do not email.",
            "expected_budget_inr": 35000, "expected_models": ["Sony WH-1000XM5"], "expected_outcome": "recommendation"}
    result = run_case(LocalClient(), case, tmp_path, timeout=20, interval=0)
    assert result["outcome"] == "completed"
    assert result["assessment"]["constraint_pass"] is True
    assert not FakeSMTP.sent
    assert export_reports([result], tmp_path)["workflow_completed"] == 1
