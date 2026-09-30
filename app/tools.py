"""The tool catalog the planner chooses from. The pipeline knows nothing else about tools."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.db import InboxDelivery, SessionLocal


@dataclass(frozen=True)
class Call:
    """Which step is calling a tool. step_id is the idempotency key for side effects, so a retry repeats nothing."""
    run_id: uuid.UUID
    step_id: uuid.UUID


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    result_model: type[BaseModel]
    fn: Callable[[BaseModel, Call], BaseModel]
    requires_approval: bool = False  # the run pauses for the operator before this tool runs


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


def send_to_inbox(args: InboxArgs, call: Call) -> InboxResult:
    """Local demo of a side-effecting tool: at most one delivery per step, however often it's retried."""
    with SessionLocal() as db:
        db.execute(insert(InboxDelivery)
                   .values(delivery_key=call.step_id, run_id=call.run_id, message=args.message)
                   .on_conflict_do_nothing(index_elements=["delivery_key"]))
        db.commit()
        delivery = db.execute(select(InboxDelivery).where(InboxDelivery.delivery_key == call.step_id)).scalar_one()
    return InboxResult(delivery_id=str(delivery.id), delivery_key=str(delivery.delivery_key))


TOOLS: dict[str, Tool] = {tool.name: tool for tool in [
    Tool("text.echo", "Returns the given text unchanged.", EchoArgs, EchoResult,
         lambda args, call: EchoResult(text=args.text)),
    Tool("inbox.send", "Delivers one message to the local inbox.", InboxArgs, InboxResult, send_to_inbox,
         requires_approval=True),
]}
