"""The LangGraph every run goes through: planner -> plan_review (paused for the operator) -> ..."""

import json
import uuid
from pathlib import Path
from typing import TypedDict

from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy.engine import make_url

from app.config import settings
from app.db import Run, SessionLocal
from app.runs import transition
from app.schemas import Plan, RunStatus
from app.tools import TOOLS

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


class State(TypedDict, total=False):
    run_id: str
    status: str


# --- the LLM call ---

def tool_catalog() -> str:
    return "\n".join(
        f"- `{tool.name}`: {tool.description}\n  args JSON schema: {json.dumps(tool.args_model.model_json_schema())}"
        for tool in TOOLS.values()
    )


def call_llm(goal: str) -> Plan:
    pre = (PROMPTS_DIR / "planner_pre.md").read_text().replace("{tools}", tool_catalog())
    post = (PROMPTS_DIR / "planner_post.md").read_text()
    # reasoning=False turns thinking off (ChatOllama). json_schema makes Ollama constrain the output to Plan.
    llm = init_chat_model(settings.llm_model, temperature=0, reasoning=False)
    return llm.with_structured_output(Plan, method="json_schema").invoke(
        [SystemMessage(pre), HumanMessage(f"Goal:\n{goal}\n\n{post}")]
    )


def validate(plan: Plan) -> list[str]:
    """Deterministic checks the schema can't express. Dependencies must point backwards, so the plan is acyclic."""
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
        errors += [f"step {step.id}: depends_on {dep!r} is not an earlier step" for dep in step.depends_on if dep not in earlier]
        earlier.add(step.id)
    return errors


# --- nodes ---

def planner(state: State) -> State:
    run_id = uuid.UUID(state["run_id"])
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        if run.status == RunStatus.CREATED:  # a run re-leased after a crash is already PLANNING
            run = transition(db, run_id, RunStatus.PLANNING, expected_version=run.state_version,
                             event_type="PLANNING_STARTED", actor="worker", payload={"model": settings.llm_model})
        try:
            plan = call_llm(run.goal)
            errors = validate(plan)
        except Exception as exc:
            errors = [f"{type(exc).__name__}: {exc}"[:1000]]
        if errors:
            run = transition(db, run_id, RunStatus.PLANNING_FAILED, expected_version=run.state_version,
                             event_type="PLANNING_FAILED", actor="worker", payload={"errors": errors},
                             error="; ".join(errors)[:2000])
        else:
            plan_json, version = plan.model_dump(), run.plan_version + 1
            run = transition(db, run_id, RunStatus.PLAN_READY, expected_version=run.state_version,
                             event_type="PLAN_READY", actor="worker",
                             payload={"plan": plan_json, "plan_version": version},
                             fields={"plan": plan_json, "plan_version": version})
        return {"status": run.status}


def plan_review(state: State) -> State:
    interrupt({"run_id": state["run_id"]})  # the graph waits here until the operator confirms (slice 4)
    return {}


def build_graph(checkpointer: PostgresSaver):
    graph = StateGraph(State)
    graph.add_node("planner", planner)
    graph.add_node("plan_review", plan_review)
    graph.add_edge(START, "planner")
    graph.add_conditional_edges("planner", lambda s: "plan_review" if s["status"] == RunStatus.PLAN_READY else END)
    graph.add_edge("plan_review", END)
    return graph.compile(checkpointer=checkpointer)


def open_checkpointer():
    """Context manager for LangGraph's Postgres checkpointer on our database (plain psycopg URL, no +driver)."""
    url = make_url(settings.database_url).set(drivername="postgresql").render_as_string(hide_password=False)
    return PostgresSaver.from_conn_string(url)
