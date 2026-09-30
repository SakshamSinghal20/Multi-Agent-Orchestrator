"""The tool catalog the planner chooses from. The pipeline knows nothing else about tools."""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    result_model: type[BaseModel]
    fn: Callable[[BaseModel], BaseModel]


class EchoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)


class EchoResult(BaseModel):
    text: str


class InboxArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=2000)


class InboxResult(BaseModel):
    delivery_id: str
    delivery_key: str


def approved_delivery_only(args: InboxArgs) -> InboxResult:
    raise RuntimeError("inbox.send must use the worker's approved delivery outbox")


TOOLS: dict[str, Tool] = {tool.name: tool for tool in [
    Tool("text.echo", "Returns the given text unchanged.", EchoArgs, EchoResult, lambda args: EchoResult(text=args.text)),
    Tool("inbox.send", "Delivers an approved message through the outbox.", InboxArgs, InboxResult, approved_delivery_only),
    # Accept plans saved by the original planning-only worker.
    Tool("echo", "Returns the given text unchanged.", EchoArgs, EchoResult, lambda args: EchoResult(text=args.text)),
]}
