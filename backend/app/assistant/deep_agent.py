"""Deep mode: a goal too big for one agent becomes a run of the planner (graph.py), driven by the worker.

Sending a Deep message creates the run, linked to the chat, and the reply becomes a "running" message holding the
run's id. The chat shows that message as the plan: the user confirms it, the worker runs the steps (the shopping
team and the assistant's skills, see skills.py), and when the run ends `deliver` writes its outcome into the message:
the final answer with its sources, or what stopped it. `deliver` is called by runs.transition in the same transaction
as the run's last status change, so the run and its message can't disagree.
"""
import logging

from fastapi import HTTPException
from sqlalchemy import select

from app.assistant.base import Event, ReplyError
from app.auth import current_owner, enforce_run_limit
from app.db import ChatMessage, Plan, Run, SessionLocal, Step
from app.preferences import profile_snapshot
from app.runs import create_run
from app.schemas import RunStatus

log = logging.getLogger(__name__)
MAX_GOAL_CHARS = 2000
CONVERSATION_CHARS = 3000
FINISHED = {RunStatus.COMPLETED, RunStatus.PLANNING_FAILED, RunStatus.EXECUTION_FAILED, RunStatus.REJECTED,
            RunStatus.ABORTED}


def transcript(history) -> str:
    """The end of the conversation, so the planner and the write-up know what "it" and "the same for Delhi" mean."""
    text = "\n\n".join(f"{'User' if m.type == 'human' else 'Assistant'}: {m.content}" for m in history)
    return text[-CONVERSATION_CHARS:]


def reply(history, content, chat_id):
    if len(content) > MAX_GOAL_CHARS:
        raise ReplyError(f"A Deep goal can be up to {MAX_GOAL_CHARS:,} characters. Shorten it and send it again.")
    with SessionLocal() as db:
        try:
            enforce_run_limit(db)
        except HTTPException as exc:
            raise ReplyError(f"{exc.detail}.")
        context = {"chat_id": str(chat_id), "conversation": transcript(history), "preferences": profile_snapshot(db)}
        run = create_run(db, content, owner=current_owner(), context=context)
    yield Event("run", {"run_id": str(run.id)})


# --- the outcome, written into the run's chat message ---

def shopping_answer(decision: dict) -> str:
    """The decision agent's pick as Markdown."""
    def line(choice):
        price = f"₹{choice['price_inr']:,.0f}" if choice.get("price_inr") else "price unknown"
        name = f"[{choice['name']}]({choice['url']})" if choice.get("url", "").startswith("http") else choice["name"]
        return f"{name}, {price} at {choice.get('store') or 'an unknown store'}"
    parts = [f"## Recommendation\n\n**{line(decision['pick'])}**\n\n{decision['pick'].get('why', '')}"]
    if decision.get("runners_up"):
        parts.append("## Runners-up\n\n" + "\n".join(f"- {line(c)}: {c.get('why', '')}" for c in decision["runners_up"]))
    if decision.get("caveats"):
        parts.append("## Caveats\n\n" + "\n".join(f"- {c}" for c in decision["caveats"]))
    return "\n\n".join(parts)


def report_of(db, run: Run) -> dict | None:
    """{title, pages} of the run's PDF report, if it made one."""
    step = db.scalar(select(Step).join(Plan, Step.plan_id == Plan.id)
                     .where(Plan.run_id == run.id, Plan.version == run.plan_version, Step.tool == "assistant.pdf",
                            Step.status == "COMPLETED"))
    return {"title": step.result["title"], "pages": step.result["pages"]} if step and step.result else None


def outcome(db, run: Run) -> tuple[str, list | None, str]:
    """(answer, sources, message status) for a finished run."""
    if run.status == RunStatus.COMPLETED:
        steps = list(db.scalars(select(Step).join(Plan, Step.plan_id == Plan.id)
                                .where(Plan.run_id == run.id, Plan.version == run.plan_version,
                                       Step.status == "COMPLETED").order_by(Step.position)))
        results = {s.tool: s.result or {} for s in steps}
        if "assistant.write" in results:
            return results["assistant.write"].get("answer", ""), results["assistant.write"].get("sources") or None, "complete"
        if "agent.decision" in results:
            return shopping_answer(results["agent.decision"]), None, "complete"
        last = steps[-1].result if steps else {}
        return (last or {}).get("answer") or "The run finished. Its steps' results are in the plan above.", \
            (last or {}).get("sources") or None, "complete"
    if run.status == RunStatus.REJECTED:
        return "The run was rejected, so the rest of the plan didn't run.", None, "complete"
    if run.status == RunStatus.ABORTED:
        return "The run was stopped.", None, "complete"
    if run.status == RunStatus.PLANNING_FAILED:
        return f"I couldn't make a plan for this. {run.error or ''}".strip(), None, "failed"
    return f"A step failed, so the run stopped: {run.error or 'no reason was recorded'}", None, "failed"


def deliver(db, run: Run):
    """Writes a finished run's outcome into its chat message. Never raises: a run must finish even if this fails."""
    try:
        message = db.scalar(select(ChatMessage).where(ChatMessage.run_id == run.id))
        if message is None or message.status != "running":
            return
        message.content, message.sources, message.status = outcome(db, run)
        message.report = report_of(db, run) if run.status == RunStatus.COMPLETED else None
    except Exception:
        log.exception("couldn't write run %s's outcome into its chat", run.id)


def settle(db, messages: list[ChatMessage]):
    """Catches up a message whose run finished before the message was saved (planning can fail within a second)."""
    for message in messages:
        if message.status == "running" and message.run_id:
            run = db.get(Run, message.run_id)
            if run is None:
                message.content, message.status = "The run this message stood for no longer exists.", "failed"
            elif run.status in FINISHED:
                deliver(db, run)
    db.commit()

