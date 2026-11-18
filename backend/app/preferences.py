"""One explicit, versioned local profile. Current requests override saved defaults."""
import re
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.constraints import constrain_requirements, email_allowed, explicit_budget
from app.auth import current_owner
from app.db import PreferenceProfile, SessionLocal
from app.schemas import Requirements

router = APIRouter(prefix="/api/v1")
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]


class PreferenceData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget_inr: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    preferred_brands: list[Text] = Field(default_factory=list, max_length=20)
    excluded_brands: list[Text] = Field(default_factory=list, max_length=20)
    priorities: list[Text] = Field(default_factory=list, max_length=20)


class PreferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0)
    data: PreferenceData


def profile_snapshot(db):
    profile = db.get(PreferenceProfile, current_owner())
    return {"version": profile.version if profile else 0,
            "data": PreferenceData.model_validate(profile.data if profile else {}).model_dump(mode="json")}


@router.get("/preferences")
def get_preferences():
    with SessionLocal() as db:
        return profile_snapshot(db)


def write_profile(expected_version, data):
    with SessionLocal() as db:
        db.execute(insert(PreferenceProfile).values(id=current_owner(), version=0, data={}).on_conflict_do_nothing())
        profile = db.scalar(select(PreferenceProfile).where(PreferenceProfile.id == current_owner()).with_for_update())
        if profile.version != expected_version:
            raise HTTPException(409, "Preferences changed; reload before saving")
        profile.data, profile.version = data, profile.version + 1
        db.commit()
        return profile_snapshot(db)


@router.put("/preferences")
def put_preferences(body: PreferenceIn):
    return write_profile(body.expected_version, body.data.model_dump(mode="json"))


@router.delete("/preferences")
def clear_preferences(expected_version: int = Query(ge=0)):
    # Keep a versioned tombstone so a stale browser cannot restore deleted memory.
    return write_profile(expected_version, PreferenceData().model_dump(mode="json"))


def explicit_exclusion(goal, brand):
    return bool(re.search(rf"\b(?:exclude|avoid|without|do not want|don't want|no)\s+(?:any\s+)?{re.escape(brand)}\b", goal, re.I))


def explicit_inclusion(goal, brand, models):
    if explicit_exclusion(goal, brand):
        return False
    return (bool(re.match(rf"\s*{re.escape(brand)}\b", goal, re.I))
            or any(re.match(rf"{re.escape(brand)}\b", m, re.I) for m in models) or bool(re.search(
        rf"\b(?:find|buy|want|need|recommend|compare|prefer|include|allow|from|by)\s+(?:me\s+)?(?:an?\s+)?{re.escape(brand)}\b", goal, re.I)))


def effective_requirements(goal: str, extracted: Requirements, context: dict | None) -> Requirements:
    context = context or {}
    override = context.get("requirements")
    if override:
        # Keep freshly extracted comparison criteria; the confirmed revision owns shopper constraints.
        fields = {k: v for k, v in override.items() if k not in {"criteria", "criteria_error"}}
        extracted = extracted.model_copy(update=fields)
    req = constrain_requirements(goal, extracted)
    if override:
        return req.model_copy(update={"email_allowed": False})
    profile = PreferenceData.model_validate((context.get("preferences") or {}).get("data") or {})
    unlimited = bool(re.search(r"\b(?:no budget(?: limit)?|without (?:a )?budget(?: limit)?|unlimited budget)\b", goal, re.I))
    budget = req.budget_inr
    if explicit_budget(goal) is None and not unlimited:
        budget = profile.budget_inr
    allow_email = req.email_allowed
    for change in context.get("plan_feedback", []):
        allow_email = allow_email and email_allowed(change)
        revised_budget = explicit_budget(change)
        if revised_budget is not None or re.search(r"\b(no budget(?: limit)?|unlimited budget)\b", change, re.I):
            budget = revised_budget
    excluded = list(req.excluded_brands)
    excluded += [brand for brand in profile.excluded_brands if not explicit_inclusion(goal, brand, req.requested_models)]
    return req.model_copy(update={"budget_inr": budget, "email_allowed": allow_email,
        "excluded_brands": list(dict.fromkeys(excluded)),
        "preferred_brands": req.preferred_brands or profile.preferred_brands,
        "priorities": list(dict.fromkeys(req.priorities + req.uses + profile.priorities))})
