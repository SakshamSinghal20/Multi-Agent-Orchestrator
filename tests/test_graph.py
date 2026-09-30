import pytest
from sqlalchemy import select

from app import graph as graph_module
from app.db import AuditEvent, Run
from app.graph import build_graph, open_checkpointer
from app.runs import create_run, transition
from app.schemas import Plan, RunStatus
from app.worker import Worker

TWO_STEPS = {"summary": "Say hello twice.", "steps": [
    {"id": "s1", "purpose": "Say hello", "tool": "text.echo", "args": {"text": "hello"}, "depends_on": []},
    {"id": "s2", "purpose": "Say it again", "tool": "text.echo", "args": {"text": "again"}, "depends_on": ["s1"]},
]}


@pytest.fixture(scope="session")
def graph():
    with open_checkpointer() as checkpointer:
        checkpointer.setup()
        yield build_graph(checkpointer)


def fake_llm(monkeypatch, plan: dict | Exception):
    def call_llm(goal):
        if isinstance(plan, Exception):
            raise plan
        return Plan.model_validate(plan)
    monkeypatch.setattr(graph_module, "call_llm", call_llm)


def plan_run(db, graph, run=None):
    run = run or create_run(db, "Say hello twice")
    assert Worker(graph=graph).tick(run.id)
    return db.get(Run, run.id, populate_existing=True)


def event_types(db, run_id):
    return db.execute(select(AuditEvent.event_type).where(AuditEvent.run_id == run_id).order_by(AuditEvent.sequence)).scalars().all()


def test_valid_plan_is_saved_and_graph_waits_for_review(db, graph, monkeypatch):
    fake_llm(monkeypatch, TWO_STEPS)
    run = plan_run(db, graph)
    assert (run.status, run.plan_version, run.error) == ("PLAN_READY", 1, None)
    assert run.plan == Plan.model_validate(TWO_STEPS).model_dump()
    assert event_types(db, run.id) == ["RUN_CREATED", "PLANNING_STARTED", "PLAN_SAVED"]
    assert graph.get_state({"configurable": {"thread_id": str(run.id)}}).next == ("plan_review",)


@pytest.mark.parametrize("step, reason", [
    ({"tool": "rm_rf"}, "unknown tool 'rm_rf'"),
    ({"args": {"txt": "hello"}}, "bad args for text.echo"),
    ({"depends_on": ["s2"]}, "depends_on 's2' is not an earlier step"),
])
def test_invalid_plan_fails_planning_with_reason(db, graph, monkeypatch, step, reason):
    bad = {**TWO_STEPS, "steps": [{**TWO_STEPS["steps"][0], **step}, TWO_STEPS["steps"][1]]}
    fake_llm(monkeypatch, bad)
    run = plan_run(db, graph)
    assert (run.status, run.plan, run.plan_version) == ("PLANNING_FAILED", None, 0)
    assert reason in run.error
    assert event_types(db, run.id)[-1] == "PLANNING_FAILED"


def test_llm_error_fails_planning(db, graph, monkeypatch):
    fake_llm(monkeypatch, ConnectionError("ollama is not running"))
    run = plan_run(db, graph)
    assert run.status == "PLANNING_FAILED"
    assert "ollama is not running" in run.error


def test_run_left_in_planning_by_a_crash_is_planned(db, graph, monkeypatch):
    fake_llm(monkeypatch, TWO_STEPS)
    run = create_run(db, "Say hello twice")
    run = transition(db, run.id, RunStatus.PLANNING, expected_version=1, event_type="PLANNING_STARTED", actor="worker")
    assert plan_run(db, graph, run).status == "PLAN_READY"


def test_claim_leases_each_run_once(db):
    run = create_run(db, "Say hello twice")
    ids = list(iter(Worker("claimer").claim, None))
    assert ids.count(run.id) == 1
    assert len(ids) == len(set(ids))
