"""What a tool is, and what it's called with: shared by the shopping team (tools.py) and the assistant's skills
(assistant/skills.py), which together make the catalogue the planner chooses from."""
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import BaseModel


class NonRetryableToolError(ValueError):
    """Repeating this operation cannot safely recover it."""


@dataclass(frozen=True)
class Call:
    """Which step is calling a tool. step_id is the idempotency key for side effects, so a retry repeats nothing.
    input is {tool: result} of every completed step upstream of this one, plus `_steps`: each of those steps in plan
    order as {key, tool, purpose, result}, for a tool that reads several steps of the same tool. requirements are the
    plan's."""
    run_id: uuid.UUID
    step_id: uuid.UUID
    input: dict = field(default_factory=dict)
    requirements: dict | None = None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    result_model: type[BaseModel]
    fn: Callable[[BaseModel, Call], BaseModel]
    requires_approval: bool = False  # the run pauses for the operator before this tool runs
    input_from: tuple[str, ...] = ()  # tools whose results this one needs; the step must come after them
