"""What every assistant agent shares.

An agent is a function `reply(history, message, chat_id)` that yields its answer as it goes: `(model, text)` pairs for
the text, with `Event`s between them for everything else the reader should see (what it's doing, the sources it will
cite, the tools it ran). chats.py turns these into Server-Sent Events and saves the finished reply.
"""
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date

from langchain_core.messages import BaseMessage


@dataclass(frozen=True)
class Event:
    """A step of a reply that isn't text: `status` (what the agent is doing), `sources` (what it will cite, saved with
    the reply) or `activity` (one tool call, saved with the reply)."""
    name: str
    data: dict


class ReplyError(Exception):
    """A failure whose message is written for the user, shown instead of the generic one."""


@dataclass(frozen=True)
class Agent:
    id: str
    label: str
    description: str  # what the router reads to choose it
    reply: Callable[[list[BaseMessage], str, uuid.UUID], Iterator[tuple[str, str] | Event]]
    # What the router should know about this agent in a given chat (the Docs agent: which documents are attached).
    # Returning None takes the agent out of the router's choices for that chat; no function means always offered.
    context: Callable[[uuid.UUID], str | None] | None = None
    routable: bool = True  # False: only the user picks it (Deep mode runs need their confirmation)


def today() -> str:
    return date.today().strftime("%A, %d %B %Y")


def recent(messages: Sequence[BaseMessage], chars: int) -> list[BaseMessage]:
    """The newest messages that fit in `chars`, oldest first."""
    kept, used = [], 0
    for m in reversed(messages):
        used += len(m.content)
        if used > chars:
            break
        kept.append(m)
    return kept[::-1]
