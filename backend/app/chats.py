"""Assistant chats: conversations, their messages, the agents a message can go to, and streamed replies.

A reply streams as Server-Sent Events over the POST that sends the message: `start` (the saved user message and the
agent chosen), `token` (text as it arrives), then `done` or `error` (the saved assistant message). The assistant
message is saved even when the reader disconnects or the model breaks mid-reply, with status `partial`.
"""
import json
import logging
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, create_model
from sqlalchemy import func, select

from app.agents import ask_llm, prompt, stream_chain
from app.auth import current_owner, enforce_message_limit
from app.db import Chat, ChatMessage, SessionLocal

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")
NEW_TITLE = "New chat"
HISTORY_CHARS = 12_000  # ~3k tokens of earlier turns; Groq's free tier allows 8k tokens a minute per model


# --- agents and the router ---

@dataclass(frozen=True)
class Agent:
    id: str
    label: str
    description: str  # what the router reads to choose it
    reply: Callable[[list[BaseMessage], str], Iterator[tuple[str, str]]]  # (history, message) -> (model, text)


def chat_reply(history, content):
    system = prompt("chat").replace("{today}", date.today().strftime("%A, %d %B %Y"))
    yield from stream_chain([SystemMessage(system), *history, HumanMessage(content)])


AGENTS = {a.id: a for a in [
    Agent("chat", "Chat", "General conversation: explanations, advice, writing, brainstorming and questions.", chat_reply),
]}


def route(content: str, requested: str) -> str:
    """The agent the user picked, else the only one, else the model's pick. A failed routing call falls back to chat
    rather than failing the message."""
    if requested != "auto":
        return requested
    if len(AGENTS) == 1:
        return next(iter(AGENTS))
    choice = create_model("Route", agent=(Literal[tuple(AGENTS)], ...))
    agents = "\n".join(f"- `{a.id}`: {a.description}" for a in AGENTS.values())
    try:
        return ask_llm(choice, prompt("router").replace("{agents}", agents), f"Message:\n{content}").agent
    except Exception:
        log.exception("routing failed; using chat")
        return "chat"


@router.get("/agents")
def agents():
    return [{"id": a.id, "label": a.label, "description": a.description} for a in AGENTS.values()]


# --- conversations ---

class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(default=NEW_TITLE, min_length=1, max_length=200)


class SendIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=8000)
    agent: str = Field(default="auto", max_length=40)


def chat_out(chat):
    return {"id": str(chat.id), "title": chat.title, "created_at": chat.created_at.isoformat(),
            "updated_at": chat.updated_at.isoformat()}


def message_out(message):
    return {"id": str(message.id), "role": message.role, "content": message.content, "agent": message.agent,
            "model": message.model, "status": message.status, "created_at": message.created_at.isoformat()}


def owned(db, chat_id, lock=False):
    query = select(Chat).where(Chat.id == chat_id, Chat.owner == current_owner())
    chat = db.scalar(query.with_for_update() if lock else query)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    return chat


@router.get("/chats")
def list_chats():
    with SessionLocal() as db:
        chats = db.scalars(select(Chat).where(Chat.owner == current_owner())
                           .order_by(Chat.updated_at.desc()).limit(200))
        return [chat_out(c) for c in chats]


@router.post("/chats", status_code=201)
def create_chat(body: ChatIn | None = None):
    with SessionLocal() as db:
        chat = Chat(owner=current_owner(), title=(body or ChatIn()).title)
        db.add(chat)
        db.commit()
        return chat_out(chat)


@router.get("/chats/{chat_id}")
def get_chat(chat_id: uuid.UUID):
    with SessionLocal() as db:
        chat = owned(db, chat_id)
        messages = db.scalars(select(ChatMessage).where(ChatMessage.chat_id == chat_id)
                              .order_by(ChatMessage.created_at, ChatMessage.role.desc()))
        return {**chat_out(chat), "messages": [message_out(m) for m in messages]}


@router.patch("/chats/{chat_id}")
def rename_chat(chat_id: uuid.UUID, body: ChatIn):
    with SessionLocal() as db:
        chat = owned(db, chat_id, lock=True)
        chat.title = body.title
        db.commit()
        return chat_out(chat)


@router.delete("/chats/{chat_id}", status_code=204)
def delete_chat(chat_id: uuid.UUID):
    with SessionLocal() as db:
        db.delete(owned(db, chat_id, lock=True))
        db.commit()
    return Response(status_code=204)


# --- sending a message ---

def history(db, chat_id) -> list[BaseMessage]:
    """The most recent turns that fit HISTORY_CHARS, oldest first. Empty (failed) replies are left out."""
    rows = db.scalars(select(ChatMessage).where(ChatMessage.chat_id == chat_id, ChatMessage.content != "")
                      .order_by(ChatMessage.created_at.desc(), ChatMessage.role.asc()).limit(50))
    picked, used = [], 0
    for m in rows:
        used += len(m.content)
        if used > HISTORY_CHARS:
            break
        picked.append(HumanMessage(m.content) if m.role == "user" else AIMessage(m.content))
    return picked[::-1]


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def failure_text(exc):
    text = str(exc).lower()
    if "rate" in text and "limit" in text or "429" in text:
        return "The model is rate-limited right now. Try again in a minute."
    return "The assistant couldn't reply. Try again."


@router.post("/chats/{chat_id}/messages")
def send_message(chat_id: uuid.UUID, body: SendIn):
    if body.agent != "auto" and body.agent not in AGENTS:
        raise HTTPException(422, f"Unknown agent {body.agent}")
    with SessionLocal() as db:
        chat = owned(db, chat_id, lock=True)
        enforce_message_limit(db)
        past = history(db, chat_id)
        if chat.title == NEW_TITLE and not past:
            chat.title = " ".join(body.content.split())[:60]
        user = ChatMessage(chat_id=chat_id, role="user", content=body.content, status="complete")
        db.add(user)
        chat.updated_at = func.now()
        db.commit()
        user_out = message_out(user)
    agent = route(body.content, body.agent)

    def events():
        parts, model, status, error = [], None, "streaming", None
        yield sse("start", {"agent": agent, "user_message": user_out})
        try:
            for model, text in AGENTS[agent].reply(past, body.content):
                parts.append(text)
                yield sse("token", {"text": text})
            status = "complete"
        except Exception as exc:
            log.exception("reply failed in chat %s", chat_id)
            status, error = ("partial" if parts else "failed"), failure_text(exc)
        finally:
            if status == "streaming":  # the reader left (Stop, closed tab) mid-reply
                status = "partial" if parts else "failed"
            with SessionLocal() as db:
                saved = ChatMessage(chat_id=chat_id, role="assistant", content="".join(parts), agent=agent,
                                    model=model, status=status)
                db.add(saved)
                db.execute(Chat.__table__.update().where(Chat.id == chat_id).values(updated_at=func.now()))
                db.commit()
        yield sse("done" if status == "complete" else "error", {"message": message_out(saved), "error": error})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
