"""HTTP routes for conversations: list, create, rename and delete chats, and send a message.

A reply streams as Server-Sent Events over the POST that sends the message: `start` (the saved user message and the
agent chosen), then any of `status`, `sources`, `activity` and `token` (text as it arrives), then `done` or `error`
(the saved assistant message). The assistant message is saved even when the reader disconnects or the model breaks
mid-reply, with status `partial`.
"""
import json
import logging
import uuid

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.assistant import deep_agent, documents, projects, registry, reports
from app.assistant.base import Event, ReplyError, recent
from app.assistant.workspace import Workspace
from app.auth import current_owner, enforce_message_limit
from app.db import Chat, ChatMessage, SessionLocal

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")
NEW_TITLE = "New chat"
HISTORY_CHARS = 12_000  # ~3k tokens of earlier turns; Groq's free tier allows 8k tokens a minute per model


@router.get("/agents")
def agents():
    return [{"id": a.id, "label": a.label, "description": a.description} for a in registry.AGENTS.values()]


# --- conversations ---

class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(default=NEW_TITLE, min_length=1, max_length=200)


class CreateChatIn(ChatIn):
    project_id: uuid.UUID | None = None


class SendIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=8000)
    agent: str = Field(default="auto", max_length=40)


def chat_out(chat):
    return {"id": str(chat.id), "title": chat.title, "project_id": str(chat.project_id) if chat.project_id else None, "created_at": chat.created_at.isoformat(),
            "updated_at": chat.updated_at.isoformat()}


def message_out(message):
    return {"id": str(message.id), "role": message.role, "content": message.content, "agent": message.agent,
            "model": message.model, "status": message.status, "sources": message.sources,
            "activity": message.activity, "run_id": str(message.run_id) if message.run_id else None, "report": message.report,
            "error": message.error, "created_at": message.created_at.isoformat()}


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
def create_chat(body: CreateChatIn | None = None):
    with SessionLocal() as db:
        body = body or CreateChatIn()
        if body.project_id:
            projects.owned_project(db, body.project_id)
        chat = Chat(owner=current_owner(), title=body.title, project_id=body.project_id)
        db.add(chat)
        db.commit()
        return chat_out(chat)


@router.get("/chats/{chat_id}")
def get_chat(chat_id: uuid.UUID):
    with SessionLocal() as db:
        chat = owned(db, chat_id)
        messages = list(db.scalars(select(ChatMessage).where(ChatMessage.chat_id == chat_id)
                                   .order_by(ChatMessage.created_at, ChatMessage.role.desc())))
        deep_agent.settle(db, messages)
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
    Workspace(chat_id).delete()
    documents.remove_all(chat_id)
    reports.remove_all(chat_id)
    return Response(status_code=204)


# --- sending a message ---

def history(db, chat_id) -> list[BaseMessage]:
    """The most recent turns that fit HISTORY_CHARS, oldest first. Empty (failed) replies are left out."""
    rows = db.scalars(select(ChatMessage).where(ChatMessage.chat_id == chat_id, ChatMessage.content != "")
                      .order_by(ChatMessage.created_at.desc(), ChatMessage.role.asc()).limit(50))
    turns = [HumanMessage(m.content) if m.role == "user" else AIMessage(m.content) for m in rows]
    return recent(turns[::-1], HISTORY_CHARS)


def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def failure_text(exc):
    if isinstance(exc, ReplyError):
        return str(exc)
    text = str(exc).lower()
    if "rate" in text and "limit" in text or "429" in text:
        return "The model is rate-limited right now. Try again in a minute."
    kind = type(exc).__name__  # the class only: an exception's message can carry hosts, paths or keys
    if "Timeout" in kind or "timed out" in text:
        return "The model took too long to answer. Try again."
    if "Connect" in kind:  # ConnectError, ConnectionError, APIConnectionError
        return "The assistant couldn't reach the model provider. Try again in a minute."
    return f"The assistant couldn't reply ({kind}). Try again."


@router.post("/chats/{chat_id}/messages")
def send_message(chat_id: uuid.UUID, body: SendIn):
    if body.agent != "auto" and body.agent not in registry.AGENTS:
        raise HTTPException(422, f"Unknown agent {body.agent}")
    with SessionLocal() as db:
        chat = owned(db, chat_id, lock=True)
        enforce_message_limit(db)
        past = history(db, chat_id)
        shared = projects.context(db, chat)
        previous = db.scalar(select(ChatMessage.agent).where(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant")
                             .order_by(ChatMessage.created_at.desc()).limit(1))
        if chat.title == NEW_TITLE and not past:
            chat.title = " ".join(body.content.split())[:60]
        user = ChatMessage(chat_id=chat_id, role="user", content=body.content, status="complete")
        db.add(user)
        chat.updated_at = func.now()
        db.commit()
        user_out = message_out(user)
    agent = registry.route(body.content, body.agent, past, previous, chat_id)

    def events():
        parts, model, sources, activity, run_id, status, error = [], None, None, [], None, "streaming", None
        message_id = uuid.uuid4()  # known before the reply is saved, so the log line can name it
        yield sse("start", {"agent": agent, "user_message": user_out})
        try:
            for item in registry.AGENTS[agent].reply(past + shared, body.content, chat_id):
                if isinstance(item, Event):
                    if item.name == "sources":
                        sources = item.data["sources"]
                    elif item.name == "activity":
                        activity.append(item.data)
                    elif item.name == "run":
                        run_id = uuid.UUID(item.data["run_id"])
                    yield sse(item.name, item.data)
                    continue
                model, text = item
                parts.append(text)
                yield sse("token", {"text": text})
            status = "running" if run_id else "complete"
        except Exception as exc:
            log.exception("reply failed in chat %s", chat_id, extra={"chat_id": str(chat_id), "message_id": str(message_id)})
            status, error = ("partial" if parts else "failed"), failure_text(exc)
        finally:
            if status == "streaming":  # the reader left (Stop, closed tab) mid-reply
                status = "partial" if parts else "failed"
            with SessionLocal() as db:
                saved = ChatMessage(id=message_id, chat_id=chat_id, role="assistant", content="".join(parts), agent=agent,
                                    model=model, status=status, sources=sources,
                                    activity=activity or None, run_id=run_id, error=error)
                db.add(saved)
                db.execute(Chat.__table__.update().where(Chat.id == chat_id).values(updated_at=func.now()))
                db.commit()
        yield sse("done" if status in ("complete", "running") else "error", {"message": message_out(saved), "error": error})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
