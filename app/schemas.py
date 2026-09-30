import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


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
    S.PLAN_READY: frozenset({S.EXECUTING, S.REJECTED, S.ABORTED}),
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

    summary: str = ""
    steps: list[PlanStep] = Field(min_length=1, max_length=5)


# --- API bodies ---

class RunCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=2000)]


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    goal: str
    owner: str
    status: RunStatus
    state_version: int
    error: str | None
    plan: dict | None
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


class StepDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    tool: Literal["text.echo", "inbox.send"]
    arguments: dict[str, str]


class PlanDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    steps: list[StepDraft] = Field(max_length=5)


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["confirm", "reject", "approve"]
    expected_version: int = Field(ge=1)


class StepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    summary: str
    tool: str
    arguments: dict
    status: str
    result: dict | None
    error: str | None


class PlanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    summary: str
    model: str
    steps: list[StepOut]


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    step_id: uuid.UUID
    payload: dict
    status: str
    created_at: datetime
