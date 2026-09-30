"""Checkpointed planning and operator review, followed by the durable worker dispatcher."""

import uuid
from datetime import datetime, timezone
from typing import TypedDict
from types import SimpleNamespace

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app import planner as ollama_planner
from app.config import settings
from app.db import Plan as SavedPlan, Run, SessionLocal, Step, ToolRegistry
from app.runs import transition
from app.schemas import Plan, PlanDraft, RunStatus
from app.tools import TOOLS


class State(TypedDict, total=False):
    run_id: str
    worker_id: str
    status: str


def active_registry():
    with SessionLocal() as db:
        return [SimpleNamespace(name=tool.name, description=tool.description,
                                argument_schema=tool.argument_schema, active=tool.active)
                for tool in db.execute(select(ToolRegistry).where(ToolRegistry.active.is_(True))).scalars()]


def call_llm(goal: str) -> Plan:
    draft = ollama_planner.make_plan(goal, active_registry())
    return Plan.model_validate({
        "summary": draft.summary,
        "steps": [{"id": f"s{index}", "purpose": step.summary,
                   "tool": step.tool, "args": step.arguments, "depends_on": []}
                  for index, step in enumerate(draft.steps, 1)],
    })


def validate(plan: Plan) -> list[str]:
    """Validate tools, argument schemas, unique IDs, and backward dependencies."""
    errors, earlier = [], set()
    for step in plan.steps:
        if step.id in earlier:
            errors.append(f"step {step.id}: duplicate id")
        tool = TOOLS.get(step.tool)
        if tool is None:
            errors.append(f"step {step.id}: unknown tool {step.tool!r}")
        else:
            try:
                tool.args_model.model_validate(step.args)
            except ValidationError as exc:
                problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'args'}: {e['msg']}" for e in exc.errors())
                errors.append(f"step {step.id}: bad args for {step.tool}: {problems}")
        errors += [f"step {step.id}: depends_on {dep!r} is not an earlier step"
                   for dep in step.depends_on if dep not in earlier]
        earlier.add(step.id)
    return errors


def planner(state: State) -> State:
    run_id = uuid.UUID(state["run_id"])
    owner = state.get("worker_id")
    with SessionLocal() as db:
        run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
        if run.status not in (RunStatus.CREATED, RunStatus.PLANNING) or run.lease_owner != owner:
            return {"status": run.status}
        if run.status == RunStatus.CREATED:
            transition(db, run_id, RunStatus.PLANNING, expected_version=run.state_version,
                       event_type="PLANNING_STARTED", actor="worker",
                       payload={"model": settings.llm_model})
        goal, expected_version = run.goal, run.state_version

    # The model call runs without a database transaction or row lock.
    errors = []
    try:
        plan = call_llm(goal)
        errors = validate(plan)
        if not errors:
            draft = PlanDraft.model_validate({
                "summary": plan.summary or "; ".join(step.purpose for step in plan.steps)[:1000],
                "steps": [{"summary": step.purpose,
                           "tool": "text.echo" if step.tool == "echo" else step.tool,
                           "arguments": step.args} for step in plan.steps],
            })
            ollama_planner.validate_draft(draft, active_registry())
    except Exception as exc:
        errors = [f"{type(exc).__name__}: {exc}"[:1000]]

    with SessionLocal() as db:
        run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
        if (run.status != RunStatus.PLANNING or run.state_version != expected_version
                or run.lease_owner != owner or not run.lease_until
                or run.lease_until <= datetime.now(timezone.utc)):
            return {"status": run.status}
        if errors:
            transition(db, run_id, RunStatus.PLANNING_FAILED, expected_version=expected_version,
                       event_type="PLANNING_FAILED", actor="worker", payload={"errors": errors},
                       error="; ".join(errors)[:2000])
        else:
            saved = SavedPlan(run_id=run_id, summary=draft.summary, model=settings.ollama_model)
            db.add(saved)
            db.flush()
            for position, step in enumerate(draft.steps, 1):
                db.add(Step(plan_id=saved.id, run_id=run_id, position=position,
                            summary=step.summary, tool=step.tool,
                            arguments=step.arguments, status="PENDING"))
            transition(db, run_id, RunStatus.PLAN_READY, expected_version=expected_version,
                       event_type="PLAN_SAVED", actor="worker", payload={"plan_id": str(saved.id)},
                       fields={"plan": plan.model_dump(), "plan_version": run.plan_version + 1}, commit=False)
            db.commit()
        return {"status": run.status}


def plan_review(state: State) -> State:
    interrupt({"run_id": state["run_id"]})
    return {"status": RunStatus.EXECUTING.value}


def build_graph(checkpointer: PostgresSaver):
    graph = StateGraph(State)
    graph.add_node("planner", planner)
    graph.add_node("plan_review", plan_review)
    graph.add_edge(START, "planner")
    graph.add_conditional_edges("planner", lambda state: "plan_review" if state["status"] == RunStatus.PLAN_READY else END)
    graph.add_edge("plan_review", END)
    return graph.compile(checkpointer=checkpointer)


def open_checkpointer():
    url = make_url(settings.database_url).set(drivername="postgresql").render_as_string(hide_password=False)
    return PostgresSaver.from_conn_string(url)
