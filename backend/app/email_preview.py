"""Build a deterministic preview from the email step's saved research."""
import hashlib
import json

from sqlalchemy import select

from app.db import Plan, Step


def preview_digest(preview: dict) -> str:
    content = {key: preview[key] for key in ("to", "subject", "body", "step_id")}
    return hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def build_preview(db, run, step=None) -> dict:
    # Import lazily: graph owns dependency traversal and imports the tool catalog.
    from app import agents, tools
    from app.graph import step_input
    from app.preferences import effective_requirements
    from app.schemas import Requirements

    plan = db.scalar(select(Plan).where(Plan.run_id == run.id, Plan.version == run.plan_version))
    if plan is None:
        raise ValueError("No current plan is available for the email preview")
    if step is None:
        step = db.scalar(select(Step).where(Step.plan_id == plan.id, Step.tool == "notify.email",
                                           Step.status == "AWAITING_APPROVAL").order_by(Step.position))
    if step is None or step.plan_id != plan.id or step.run_id != run.id or step.tool != "notify.email":
        raise ValueError("No email step is awaiting approval")
    requirements = effective_requirements(run.goal, Requirements.model_validate(plan.requirements or {
        "category": "", "budget_inr": None, "uses": [], "must_haves": []}), run.context)
    if not requirements.email_allowed:
        raise ValueError("Email is disabled by the shopper's request")
    inputs = step_input(db, step)
    if not inputs.get("agent.decision"):
        raise ValueError("The email preview needs a completed recommendation")
    decision = agents.DecisionResult.model_validate(inputs["agent.decision"])
    args = tools.EmailArgs.model_validate(step.arguments)
    preview = {"to": tools.settings.notify_email, "subject": args.subject,
               "body": tools.email_body(decision, requirements.model_dump(mode="json")), "step_id": str(step.id)}
    return {**preview, "digest": preview_digest(preview)}
