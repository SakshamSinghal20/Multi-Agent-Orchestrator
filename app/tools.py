"""The tool catalog the planner chooses from. The pipeline knows nothing else about tools."""

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    result_model: type[BaseModel]
    fn: Callable[[BaseModel], BaseModel]


class EchoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str


class EchoResult(BaseModel):
    text: str


# Neutral stub so the planner has something to choose and dispatch has something to call.
# Removed when the per-use-case tool registry lands.
TOOLS: dict[str, Tool] = {tool.name: tool for tool in [
    Tool("echo", "Returns the given text unchanged.", EchoArgs, EchoResult, lambda args: EchoResult(text=args.text)),
]}
