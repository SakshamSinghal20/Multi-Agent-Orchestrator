"""Confirmed requirement revisions start linked runs; past recommendations stay intact."""
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.db import RequirementRevision, Run, Plan, SessionLocal
from app.auth import enforce_run_limit, require_run_owner
from app.preferences import Text
from app.runs import append_event
from app.schemas import Requirements

router = APIRouter(prefix="/api/v1")


class RevisionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget_inr: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    uses: list[Text] = Field(default_factory=list, max_length=20)
    must_haves: list[Text] = Field(default_factory=list, max_length=20)
    requested_models: list[Text] = Field(default_factory=list, max_length=10)
    priorities: list[Text] = Field(default_factory=list, max_length=20)
    excluded_brands: list[Text] = Field(default_factory=list, max_length=20)
    preferred_brands: list[Text] = Field(default_factory=list, max_length=20)


class RevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    patch: RevisionPatch = Field(default_factory=RevisionPatch)
    reason: str = Field(default="Updated shopper requirements", max_length=2000)
    refresh_prices: bool = False


class RevisionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    decision: str = Field(pattern="^(confirm|reject)$")


def revision_dump(r):
    return {"id": str(r.id), "run_id": str(r.run_id), "version": r.version,
        "base_plan_version": r.base_plan_version, "status": r.status, "goal": r.goal,
        "reason": r.reason, "requirements": r.requirements, "refresh_prices": r.refresh_prices,
        "child_run_id": str(r.child_run_id) if r.child_run_id else None, "created_at": r.created_at.isoformat()}


def lock_source(db, run_id, expected_version=None):
    run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
    require_run_owner(run)
    if expected_version is not None and run.state_version != expected_version:
        raise HTTPException(409, "The source run changed; reload before revising it")
    return run


def revision_goal(req):
    budget = f"Budget under INR {req.budget_inr:g}." if req.budget_inr is not None else "No budget limit."
    goal = f"Research {req.category}. {budget}"
    for label, values in [("Uses", req.uses), ("Must have", req.must_haves), ("Requested models", req.requested_models),
                          ("Priorities", req.priorities), ("Excluded brands", req.excluded_brands),
                          ("Preferred brands", req.preferred_brands)]:
        if values:
            goal += f" {label}: {'; '.join(values)}."
    goal += " Do not email."
    if len(goal) > 2000:
        raise HTTPException(422, "These requirements are too long; shorten the lists before proposing a revision")
    return goal


def propose_revision(run_id, expected_version, patch: dict, reason: str, refresh_prices=False):
    updates = RevisionPatch.model_validate(patch).model_dump(exclude_unset=True, mode="json")
    with SessionLocal() as db:
        run = lock_source(db, run_id, expected_version)
        if run.status in {"CREATED", "PLANNING", "EXECUTING"}:
            raise HTTPException(409, "Wait for the current research or plan to finish before revising it")
        plan = db.scalar(select(Plan).where(Plan.run_id == run.id, Plan.version == run.plan_version))
        if plan is None or not plan.requirements:
            raise HTTPException(409, "No saved requirements are available to revise")
        req = Requirements.model_validate({"category": "", "budget_inr": None, "uses": [], "must_haves": [],
                                           **plan.requirements})
        if "requested_models" in updates and "must_haves" not in updates:
            # Named models are also derived must-haves in the original extraction.
            # Replacing that list must not keep the old model as a hidden constraint.
            old_models = {m.casefold() for m in req.requested_models}
            updates["must_haves"] = [m for m in req.must_haves if m.casefold() not in old_models]
        req = req.model_copy(update=updates)
        req.email_allowed = False
        if not updates and not refresh_prices:
            raise HTTPException(422, "Provide a requirement change or request a price refresh")
        version = (db.scalar(select(func.max(RequirementRevision.version)).where(RequirementRevision.run_id == run.id)) or 0) + 1
        revision = RequirementRevision(run_id=run.id, version=version, base_plan_version=plan.version,
            status="PROPOSED", goal=revision_goal(req), reason=reason, requirements=req.model_dump(mode="json"),
            source_plan_id=plan.id, refresh_prices=refresh_prices)
        db.add(revision); db.flush()
        append_event(db, run.id, "REQUIREMENTS_PROPOSED", "operator", {"revision_id": str(revision.id), "version": version})
        db.commit()
        return revision


@router.get("/runs/{run_id}/revisions")
def get_revisions(run_id: uuid.UUID):
    with SessionLocal() as db:
        require_run_owner(db.get(Run, run_id))
        return [revision_dump(r) for r in db.scalars(select(RequirementRevision).where(RequirementRevision.run_id == run_id)
                                                   .order_by(RequirementRevision.version))]


@router.post("/runs/{run_id}/revisions", status_code=201)
def post_revision(run_id: uuid.UUID, body: RevisionIn):
    return revision_dump(propose_revision(run_id, body.expected_version, body.patch.model_dump(exclude_unset=True), body.reason, body.refresh_prices))


@router.post("/runs/{run_id}/revisions/{revision_id}/decision")
def decide_revision(run_id: uuid.UUID, revision_id: uuid.UUID, body: RevisionDecision):
    with SessionLocal() as db:
        run = lock_source(db, run_id, body.expected_version)
        revision = db.scalar(select(RequirementRevision).where(RequirementRevision.id == revision_id,
                             RequirementRevision.run_id == run_id).with_for_update())
        if revision is None:
            raise HTTPException(404, "Requirement revision not found")
        target = "CONFIRMED" if body.decision == "confirm" else "REJECTED"
        if revision.status == target:
            return revision_dump(revision)
        if revision.status != "PROPOSED" or run.plan_version != revision.base_plan_version:
            raise HTTPException(409, "This revision is no longer pending or its source plan changed")
        if target == "CONFIRMED":
            enforce_run_limit(db)
            # Create in the same transaction as the decision to prevent duplicate children.
            child = Run(owner=run.owner, goal=revision.goal, status="CREATED", state_version=1,
                context={"parent_run_id": str(run.id), "revision_id": str(revision.id),
                         "requirements": revision.requirements, "reuse_plan_id": str(revision.source_plan_id),
                         "refresh_prices": revision.refresh_prices})
            db.add(child); db.flush()
            revision.child_run_id = child.id
            append_event(db, child.id, "RUN_CREATED", "operator", {"goal": child.goal, "owner": child.owner, "to": "CREATED", "version": 1})
        revision.status = target
        append_event(db, run.id, "REQUIREMENTS_" + target, "operator", {"revision_id": str(revision.id), "child_run_id": str(revision.child_run_id) if revision.child_run_id else None})
        db.commit()
        return revision_dump(revision)
