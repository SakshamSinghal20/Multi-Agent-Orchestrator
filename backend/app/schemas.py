import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.evidence import Evidence


class RunStatus(StrEnum):
    CREATED = "CREATED"
    PLANNING = "PLANNING"
    PLAN_READY = "PLAN_READY"
    EXECUTING = "EXECUTING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    PLANNING_FAILED = "PLANNING_FAILED"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    REJECTED = "REJECTED"
    ABORTED = "ABORTED"


S = RunStatus

# The only legal status moves. Anything not listed here is refused by runs.transition().
TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    S.CREATED: frozenset({S.PLANNING, S.ABORTED}),
    S.PLANNING: frozenset({S.PLAN_READY, S.PLANNING_FAILED, S.ABORTED}),
    S.PLAN_READY: frozenset({S.PLANNING, S.EXECUTING, S.REJECTED, S.ABORTED}),
    S.EXECUTING: frozenset({S.AWAITING_APPROVAL, S.COMPLETED, S.EXECUTION_FAILED, S.ABORTED}),
    S.AWAITING_APPROVAL: frozenset({S.EXECUTING, S.REJECTED, S.ABORTED}),
    S.COMPLETED: frozenset(),
    S.PLANNING_FAILED: frozenset(),
    S.EXECUTION_FAILED: frozenset(),
    S.REJECTED: frozenset(),
    S.ABORTED: frozenset(),
}


# --- the plan the LLM returns: {"steps": [{"id", "purpose", "tool", "args", "depends_on"}]} ---

class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    purpose: str
    tool: str
    args: dict
    depends_on: list[str] = Field(default_factory=list)


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    steps: list[PlanStep] = Field(max_length=8)  # empty = the goal can't be done; validate() says why


# --- what the shopper needs, from the requirement agent; confirmed by the operator with the plan ---

class Needs(BaseModel):
    """What the request itself says, as the requirement agent reads it."""
    model_config = ConfigDict(extra="forbid")

    category: str
    budget_inr: float | None
    uses: list[str]
    must_haves: list[str]
    requested_models: list[str] = Field(default_factory=list)
    preferred_brands: list[str] = Field(default_factory=list)
    excluded_brands: list[str] = Field(default_factory=list)
    priorities: list[str] = Field(default_factory=list)


class Criterion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    why: str
    target: str
    source_url: str
    evidence_quote: str = ""
    advisory: bool = True  # guide advice cannot replace an explicit shopper requirement
    evidence: Evidence | None = None


class Requirements(Needs):
    email_allowed: bool = True  # from explicit goal constraints, not the LLM
    criteria: list[Criterion] = []  # what matters for this kind of product, from buying guides fetched from the web
    criteria_error: str | None = None  # why there are no criteria, if fetching them failed


# --- API bodies ---

class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000)]
    use_preferences: bool = True


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    goal: str
    context: dict = Field(default_factory=dict)
    owner: str
    status: RunStatus
    state_version: int
    error: str | None
    plan_version: int
    created_at: datetime
    updated_at: datetime


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sequence: int
    event_type: str
    actor: str
    payload: dict
    occurred_at: datetime


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["confirm", "approve", "reject"]
    expected_version: int = Field(ge=1)
    preview_digest: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


class StepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    step_key: str
    depends_on: list[str]
    summary: str
    tool: str
    arguments: dict
    status: str
    result: dict | None
    error: str | None


class PlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version: int
    summary: str
    model: str
    requirements: dict | None
    steps: list[StepOut]
