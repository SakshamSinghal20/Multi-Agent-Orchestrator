import pytest
from sqlalchemy import select

from app import graph as graph_module
from app.db import AuditEvent, Plan as SavedPlan, Run, Step
from app.graph import build_graph, open_checkpointer
from app.runs import create_run, transition
from app.schemas import Plan, RunStatus
from app.worker import Worker

TWO_STEPS = {"summary": "Shortlist and price.", "steps": [
    {"id": "s1", "purpose": "Shortlist", "tool": "agent.research", "args": {"query": "Sony WH-1000XM5"}, "depends_on": []},
    {"id": "s2", "purpose": "Price", "tool": "agent.price", "args": {}, "depends_on": ["s1"]},
]}


@pytest.fixture(scope="session")
def graph():
    with open_checkpointer() as checkpointer:
        checkpointer.setup()
        yield build_graph(checkpointer)


def fake_llm(monkeypatch, plan: dict | Exception):
    def call_llm(goal, tools, requirements, conversation=""):
        if isinstance(plan, Exception):
            raise plan
        return Plan.model_validate(plan)
    monkeypatch.setattr(graph_module, "call_llm", call_llm)


def plan_run(db, graph, run=None):
    run = run or create_run(db, "Find the cheapest Sony WH-1000XM5")
    assert Worker(graph=graph).tick(run.id)
    return db.get(Run, run.id, populate_existing=True)


def event_types(db, run_id):
    # Keep state-machine assertions independent of additive observability events.
    return db.execute(select(AuditEvent.event_type).where(AuditEvent.run_id == run_id,
                      AuditEvent.event_type != "WORKER_METRICS").order_by(AuditEvent.sequence)).scalars().all()


def test_valid_plan_is_saved_and_graph_waits_for_review(db, graph, monkeypatch):
    fake_llm(monkeypatch, TWO_STEPS)
    run = plan_run(db, graph)
    assert (run.status, run.plan_version, run.error) == ("PLAN_READY", 1, None)
    saved = db.execute(select(SavedPlan).where(SavedPlan.run_id == run.id)).scalar_one()
    assert (saved.version, saved.summary) == (1, "Shortlist and price.")
    steps = db.execute(select(Step).where(Step.plan_id == saved.id).order_by(Step.position)).scalars().all()
    assert [(s.step_key, s.tool, s.arguments, s.depends_on) for s in steps] == [
        ("s1", "agent.research", {"query": "Sony WH-1000XM5"}, []),
        ("s2", "agent.price", {}, ["s1"]),
    ]
    assert event_types(db, run.id) == ["RUN_CREATED", "PLANNING_STARTED", "PLAN_SAVED"]
    plan_saved = db.execute(select(AuditEvent).where(AuditEvent.run_id == run.id, AuditEvent.event_type == "PLAN_SAVED")).scalar_one()
    assert plan_saved.payload["plan"] == Plan.model_validate(TWO_STEPS).model_dump()
    assert plan_saved.payload["requirements"] == saved.requirements
    assert saved.requirements["must_haves"] == ["Sony WH-1000XM5"]
    assert graph.get_state({"configurable": {"thread_id": str(run.id)}}).next == ("plan_review",)


@pytest.mark.parametrize("step, reason", [
    ({"tool": "rm_rf"}, "unknown tool 'rm_rf'"),
    ({"args": {"product": "hello"}}, "bad args for agent.research"),
    ({"depends_on": ["s2"]}, "depends_on 's2' is not an earlier step"),
])
def test_invalid_plan_fails_planning_with_reason(db, graph, monkeypatch, step, reason):
    bad = {**TWO_STEPS, "steps": [{**TWO_STEPS["steps"][0], **step}, TWO_STEPS["steps"][1]]}
    fake_llm(monkeypatch, bad)
    run = plan_run(db, graph)
    assert (run.status, run.plan_version) == ("PLANNING_FAILED", 0)
    assert reason in run.error
    assert event_types(db, run.id)[-1] == "PLANNING_FAILED"


def test_llm_error_fails_planning(db, graph, monkeypatch):
    fake_llm(monkeypatch, ConnectionError("ollama is not running"))
    run = plan_run(db, graph)
    assert run.status == "PLANNING_FAILED"
    assert "ollama is not running" in run.error


def test_run_left_in_planning_by_a_crash_is_planned(db, graph, monkeypatch):
    fake_llm(monkeypatch, TWO_STEPS)
    run = create_run(db, "Find the cheapest Sony WH-1000XM5")
    run = transition(db, run.id, RunStatus.PLANNING, expected_version=1, event_type="PLANNING_STARTED", actor="worker")
    assert plan_run(db, graph, run).status == "PLAN_READY"


def test_claim_leases_each_run_once(db):
    run = create_run(db, "Find the cheapest Sony WH-1000XM5")
    ids = list(iter(Worker("claimer").claim, None))
    assert ids.count(run.id) == 1
    assert len(ids) == len(set(ids))


def test_registry_follows_code_and_switches_tools_off(db, graph, monkeypatch):
    from app.db import ToolRegistry
    from app.tools import TOOLS, active_tools, sync_registry

    sync_registry()
    rows = {row.name: row for row in db.execute(select(ToolRegistry).execution_options(populate_existing=True)).scalars()}
    for name, tool in TOOLS.items():
        assert rows[name].argument_schema == tool.args_model.model_json_schema()
        assert rows[name].requires_approval == tool.requires_approval
    offered = []
    monkeypatch.setattr(graph_module, "call_llm", lambda goal, tools, requirements, conversation="": offered.append(set(tools)) or Plan.model_validate(TWO_STEPS))
    rows["notify.email"].active = False
    db.commit()
    try:
        assert "notify.email" not in active_tools()
        plan_run(db, graph)
        # A run from the research page (no chat) is offered the shopping team only, never the assistant's skills.
        assert offered == [{name for name in TOOLS if name.startswith("agent.")}]
    finally:
        rows["notify.email"].active = True
        db.commit()
