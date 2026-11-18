"""The LangGraph every run goes through: planner -> plan_review (pause) -> dispatch, looping one step at a time.
A tool that requires approval pauses the run again before it runs. Both pauses are interrupt()s; the API applies
the operator's decision to runs.status, and the worker resumes the graph."""

import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.agents import extract_requirements
from app.assistant import skills
from app.llm import ask_llm, prompt
from app.config import settings
from app.constraints import constrain_requirements, explicit_budget
from app.db import Plan as SavedPlan, Run, SessionLocal, Step
from app.runs import append_event, transition
from app.schemas import Plan, Requirements, RunStatus
from app.runtime import measure
from app.preferences import effective_requirements
from app.tools import TOOLS, Call, Tool, NonRetryableToolError, active_tools

# ponytail: a failing tool is retried in-process with a short backoff; a longer outage fails the run.
# Move to durable scheduled retries if real external tools need them.
MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 1.0


class LeaseLost(Exception):
    """The worker's lease on the run ran out, so another worker may hold it now. The node stops without writing, the
    graph stays at that node in its checkpoint, and whoever claims the run next continues from there."""


class State(TypedDict, total=False):
    run_id: str
    status: str


# --- the LLM call ---

def tool_catalog(tools: dict[str, Tool]) -> str:
    return "\n".join(
        f"- `{tool.name}`: {tool.description}"
        + (f" Reads the results of {', '.join(f'`{t}`' for t in tool.input_from)}, so it must come after those steps "
           "in depends_on (directly or through another step)." if tool.input_from else "")
        + (" Needs operator approval, so use it at most once, as the final step." if tool.requires_approval else "")
        + f"\n  args JSON schema: {json.dumps(tool.args_model.model_json_schema())}"
        for tool in tools.values()
    )


def call_llm(goal: str, tools: dict[str, Tool], requirements: Requirements, conversation: str = "") -> Plan:
    pre = prompt("planner_pre").replace("{tools}", tool_catalog(tools))
    earlier = f"The conversation before this goal, for context:\n{conversation}\n\n" if conversation else ""
    return ask_llm(Plan, pre, f"{earlier}Goal:\n{goal}\n\nRequirements (from the requirement agent):\n"
                              f"{requirements.model_dump_json(exclude={'criteria', 'criteria_error'})}\n\n"
                              f"{prompt('planner_post')}")


def constrain_plan(plan: Plan, requirements: Requirements) -> Plan:
    """Keep saved plan descriptions consistent with the authoritative constraints."""
    plan = plan.model_copy(deep=True)
    if not requirements.email_allowed and any(s.tool == "notify.email" for s in plan.steps):
        plan.steps = [s for s in plan.steps if s.tool != "notify.email"]
        plan.summary = "Research, compare and recommend products here."
    if requirements.budget_inr is not None and plan.steps:
        cap = f"₹{requirements.budget_inr:,}"
        plan.summary = f"Compare {requirements.category or 'products'} within the budget of {cap}."
        for step in plan.steps:
            try:
                stated = explicit_budget(step.purpose)
            except ValueError:
                stated = -1  # conflicting amounts in model prose are also replaced
            if stated is not None and stated != requirements.budget_inr:
                step.purpose = f"{step.tool}: use the shopper's budget of {cap}."
    return plan


def validate(plan: Plan, tools: dict[str, Tool] = TOOLS) -> list[str]:
    """Deterministic checks the schema can't express. Dependencies must point backwards, so the plan is acyclic."""
    if not plan.steps:
        return [f"The goal can't be done with the available tools: {plan.summary or 'no reason given'}"]
    errors, upstream, tool_of = [], {}, {step.id: step.tool for step in plan.steps}
    for position, step in enumerate(plan.steps, 1):
        if step.id in upstream:
            errors.append(f"step {step.id}: duplicate id")
        earlier = [dep for dep in step.depends_on if dep in upstream]
        ups = set(earlier).union(*(upstream[dep] for dep in earlier))  # directly or through another step
        tool = tools.get(step.tool)
        if tool is None:
            errors.append(f"step {step.id}: unknown tool {step.tool!r}")
        else:
            if tool.requires_approval and position != len(plan.steps):
                errors.append(f"step {step.id}: {step.tool} needs approval, so it can only be the final step")
            errors += [f"step {step.id}: {step.tool} reads the {needed} result, so it must depend on that step"
                       for needed in tool.input_from if needed not in {tool_of[up] for up in ups}]
            try:
                tool.args_model.model_validate(step.args)
            except ValidationError as exc:
                problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'args'}: {e['msg']}" for e in exc.errors())
                errors.append(f"step {step.id}: bad args for {step.tool}: {problems}")
        errors += [f"step {step.id}: depends_on {dep!r} is not an earlier step"
                   for dep in step.depends_on if dep not in upstream]
        upstream[step.id] = ups
    return errors


# --- nodes. The worker passes its id in config["configurable"]["worker_id"]; nodes only write while it holds the lease.

def holds_lease(run: Run, worker_id: str) -> bool:
    return run.lease_owner == worker_id and run.lease_until is not None and run.lease_until > datetime.now(timezone.utc)


def current_status(run_id: uuid.UUID) -> str:
    with SessionLocal() as db:
        return db.get(Run, run_id).status


def planner(state: State, config: RunnableConfig) -> State:
    run_id = uuid.UUID(state["run_id"])
    owner = config["configurable"]["worker_id"]
    with SessionLocal() as db:
        run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
        if run.status not in (RunStatus.CREATED, RunStatus.PLANNING) or run.lease_owner != owner:
            return {"status": run.status}
        if run.status == RunStatus.CREATED:
            transition(db, run_id, RunStatus.PLANNING, expected_version=run.state_version,
                       event_type="PLANNING_STARTED", actor="worker",
                       payload={"model": settings.llm_model})
        goal, expected_version, context = run.goal, run.state_version, run.context or {}
        goal_with_changes = "\n\n".join([goal, *context.get("plan_feedback", [])])

    # The model call runs without a database transaction or row lock.
    try:
        with measure("planning"):
            requirements = effective_requirements(goal, extract_requirements(goal_with_changes), context)
            tools = active_tools()
            if not requirements.email_allowed:
                tools.pop("notify.email", None)
            for name in skills.unavailable(context):  # a research-page run plans the shopping team alone
                tools.pop(name, None)
            if context.get("chat_id") and not re.search(r"\be-?mail", goal_with_changes, re.I):
                tools.pop("notify.email", None)  # a chat gets the answer in the chat; email only when the goal asks
            planning_goal = goal_with_changes
            if context.get("previous_steps"):
                prior = "\n".join(context["previous_steps"])
                planning_goal += f"\n\nRevise these prior steps according to the requested changes above:\n{prior}"
            plan = constrain_plan(call_llm(planning_goal, tools, requirements, context.get("conversation", "")), requirements)
            if "notify.email" not in tools:  # the model may add it anyway; it isn't one of this run's tools
                plan.steps = [step for step in plan.steps if step.tool != "notify.email"]
            errors = validate(plan, tools)
    except Exception as exc:
        errors = [f"{type(exc).__name__}: {exc}"[:1000]]

    with SessionLocal() as db:
        run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
        if run.status != RunStatus.PLANNING or run.state_version != expected_version or not holds_lease(run, owner):
            return {"status": run.status}
        if errors:
            transition(db, run_id, RunStatus.PLANNING_FAILED, expected_version=expected_version,
                       event_type="PLANNING_FAILED", actor="worker", payload={"errors": errors},
                       error="; ".join(errors)[:2000])
        else:
            version = run.plan_version + 1
            summary = plan.summary or "; ".join(step.purpose for step in plan.steps)[:1000]
            saved = SavedPlan(run_id=run_id, version=version, summary=summary, model=settings.llm_model,
                              requirements=requirements.model_dump(mode="json"))
            db.add(saved)
            db.flush()
            for position, step in enumerate(plan.steps, 1):
                db.add(Step(plan_id=saved.id, run_id=run_id, position=position, step_key=step.id,
                            depends_on=step.depends_on, summary=step.purpose, tool=step.tool,
                            arguments=step.args, status="PENDING"))
            transition(db, run_id, RunStatus.PLAN_READY, expected_version=expected_version,
                       event_type="PLAN_SAVED", actor="worker",
                       payload={"plan_id": str(saved.id), "plan_version": version, "plan": plan.model_dump(),
                                "requirements": requirements.model_dump(mode="json")},
                       fields={"plan_version": version}, commit=False)
            db.commit()
        return {"status": run.status}


def plan_review(state: State) -> State:
    interrupt({"pause": "plan_review", "run_id": state["run_id"]})
    # Resumed: the API already moved the run to EXECUTING (confirmed) or REJECTED.
    return {"status": current_status(uuid.UUID(state["run_id"]))}


def next_step(db, run: Run) -> Step | None:
    """The first unfinished step of the run's current plan version."""
    return db.execute(
        select(Step).join(SavedPlan, Step.plan_id == SavedPlan.id)
        .where(SavedPlan.run_id == run.id, SavedPlan.version == run.plan_version,
               Step.status.in_(("PENDING", "AWAITING_APPROVAL")))
        .order_by(Step.position).limit(1)
    ).scalar_one_or_none()


def step_input(db, step: Step) -> dict:
    """{tool: result} of every completed step upstream of this one (its depends_on, theirs, and so on), so a step
    sees everything the steps before it found. If two upstream steps ran the same tool, the later one wins there;
    `_steps` lists each of them in plan order, for a tool (the final write-up) that reads them all."""
    plan = {s.step_key: s for s in db.execute(select(Step).where(Step.plan_id == step.plan_id)).scalars()}
    seen, todo = set(), list(step.depends_on)
    while todo:
        key = todo.pop()
        if key in plan and key not in seen:
            seen.add(key)
            todo += plan[key].depends_on
    upstream = sorted((plan[key] for key in seen if plan[key].status == "COMPLETED"), key=lambda s: s.position)
    return {**{s.tool: s.result for s in upstream},
            "_steps": [{"key": s.step_key, "tool": s.tool, "purpose": s.summary, "result": s.result} for s in upstream]}


def plan_requirements(db, step: Step) -> dict | None:
    return db.execute(select(SavedPlan.requirements).where(SavedPlan.id == step.plan_id)).scalar_one()


def dispatch(state: State, config: RunnableConfig) -> State:
    """Runs the next step. Re-runs from the top when resumed after an approval, so everything before interrupt()
    is idempotent, and the tool gets the step id as its idempotency key in case a crash repeats the call."""
    run_id = uuid.UUID(state["run_id"])
    owner = config["configurable"]["worker_id"]
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        if run.status not in (RunStatus.EXECUTING, RunStatus.AWAITING_APPROVAL):
            return {"status": run.status}
        if not holds_lease(run, owner):
            raise LeaseLost(run_id)
        step = next_step(db, run)
        if step is None:
            run = transition(db, run_id, RunStatus.COMPLETED, expected_version=run.state_version,
                             event_type="RUN_COMPLETED", actor="worker")
            return {"status": run.status}
        tool = TOOLS.get(step.tool)
        if tool is None:
            run = transition(db, run_id, RunStatus.EXECUTION_FAILED, expected_version=run.state_version,
                             event_type="EXECUTION_FAILED", actor="worker", error=f"Unknown tool {step.tool}")
            return {"status": run.status}
        step_id, arguments, tool_input = step.id, step.arguments, step_input(db, step)
        reuse_id = (run.context or {}).get("reuse_plan_id")
        if reuse_id:
            source = db.get(SavedPlan, uuid.UUID(reuse_id))
            parent = db.get(Run, source.run_id) if source else None
            if parent and parent.owner == run.owner and str(parent.id) == run.context.get("parent_run_id"):
                saved_steps = db.execute(select(Step).where(Step.plan_id == source.id, Step.status == "COMPLETED",
                                         Step.tool.in_(("agent.specs", "agent.review")))).scalars()
                tool_input["_reuse"] = {s.tool: s.result for s in saved_steps if s.result}
                tool_input["_reuse"]["source_plan_id"] = str(source.id)
        requirements = plan_requirements(db, step)
        try:
            requirements = effective_requirements(run.goal, Requirements.model_validate(requirements or {
                "category": "", "budget_inr": None, "uses": [], "must_haves": []}), run.context).model_dump(mode="json")
            if step.tool == "notify.email" and not requirements["email_allowed"]:
                raise NonRetryableToolError("Email is disabled by the shopper's request")
        except ValueError as exc:
            step.status, step.error = "FAILED", str(exc)
            transition(db, run_id, RunStatus.EXECUTION_FAILED, expected_version=run.state_version,
                       event_type="EXECUTION_FAILED", actor="worker", error=str(exc), commit=False)
            db.commit()
            return {"status": run.status}
        if tool.requires_approval and step.status == "PENDING":
            step.status = "AWAITING_APPROVAL"
            transition(db, run_id, RunStatus.AWAITING_APPROVAL, expected_version=run.state_version,
                       event_type="APPROVAL_REQUESTED", actor="worker",
                       payload={"step_id": str(step.id), "tool": step.tool, "args": step.arguments,
                                "input": tool_input}, commit=False)
            db.commit()

    if tool.requires_approval:
        interrupt({"pause": "approval", "step_id": str(step_id)})
        # Resumed: the API already moved the run to EXECUTING (approved) or REJECTED.
        status = current_status(run_id)
        if status != RunStatus.EXECUTING:
            return {"status": status}

    for attempt in range(1, MAX_ATTEMPTS + 1):
        # Cancellation is cooperative: finish an in-flight request, start no new tools.
        status = current_status(run_id)
        if status != RunStatus.EXECUTING:
            return {"status": status}
        try:
            args = tool.args_model.model_validate(arguments)
            with measure(tool.name):
                result = tool.result_model.model_validate(tool.fn(args, Call(run_id=run_id, step_id=step_id, input=tool_input,
                                                                             requirements=requirements)))
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:500]
            status = record_step(run_id, step_id, owner, attempt, error=error,
                                 terminal=isinstance(exc, NonRetryableToolError))["status"]
            if status != RunStatus.EXECUTING:
                return {"status": status}
            time.sleep(RETRY_DELAY_SECONDS * attempt)
            continue
        return record_step(run_id, step_id, owner, attempt, result=result.model_dump(mode="json"))


def record_step(run_id: uuid.UUID, step_id: uuid.UUID, owner: str, attempt: int,
                result: dict | None = None, error: str | None = None, terminal: bool = False) -> State:
    """Saves one attempt. Success completes the step; the last failed attempt fails the step and the run."""
    with SessionLocal() as db:
        run = db.execute(select(Run).where(Run.id == run_id).with_for_update()).scalar_one()
        if run.status != RunStatus.EXECUTING:
            return {"status": run.status}
        if not holds_lease(run, owner):
            raise LeaseLost(run_id)
        step = db.get(Step, step_id)
        step.attempts = attempt
        if error is None:
            step.status, step.result, step.error = "COMPLETED", result, None
            append_event(db, run_id, "STEP_COMPLETED", "worker", {"step_id": str(step_id), "result": result})
        else:
            step.error = error
            append_event(db, run_id, "STEP_FAILED", "worker", {"step_id": str(step_id), "attempt": attempt, "error": error})
            if terminal or attempt == MAX_ATTEMPTS:
                step.status = "FAILED"
                transition(db, run_id, RunStatus.EXECUTION_FAILED, expected_version=run.state_version,
                           event_type="EXECUTION_FAILED", actor="worker", error=error, commit=False)
        db.commit()
        return {"status": run.status}


def build_graph(checkpointer: PostgresSaver):
    graph = StateGraph(State)
    graph.add_node("planner", planner)
    graph.add_node("plan_review", plan_review)
    graph.add_node("dispatch", dispatch)
    graph.add_edge(START, "planner")
    graph.add_conditional_edges("planner", lambda state: "plan_review" if state["status"] == RunStatus.PLAN_READY else END)
    # EXECUTING means "keep going": after the plan is confirmed, and after each completed step.
    keep_going = lambda state: "dispatch" if state["status"] == RunStatus.EXECUTING else END
    graph.add_conditional_edges("plan_review", keep_going)
    graph.add_conditional_edges("dispatch", keep_going)
    return graph.compile(checkpointer=checkpointer)


def open_checkpointer():
    url = make_url(settings.database_url).set(drivername="postgresql").render_as_string(hide_password=False)
    return PostgresSaver.from_conn_string(url)
