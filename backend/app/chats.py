"""Assistant chats: conversations, their messages, the agents a message can go to, and streamed replies.

A reply streams as Server-Sent Events over the POST that sends the message: `start` (the saved user message and the
agent chosen), then any of `status` (what the agent is doing), `sources` (what it will cite) and `token` (text as it
arrives), then `done` or `error` (the saved assistant message). The assistant message is saved even when the reader
disconnects or the model breaks mid-reply, with status `partial`.
"""
import io
import json
import logging
import re
import uuid
import zipfile
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import date
from itertools import chain, zip_longest
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, create_model
from sqlalchemy import func, select

from app import web
from app.agents import Event, ask_llm, prompt, stream_chain
from app.coding import Workspace, coding_reply
from app.auth import current_owner, enforce_message_limit
from app.db import Chat, ChatMessage, SessionLocal
from app.stores import fetch_http

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1")
NEW_TITLE = "New chat"
HISTORY_CHARS = 12_000  # ~3k tokens of earlier turns; Groq's free tier allows 8k tokens a minute per model


# --- agents and the router ---

class ReplyError(Exception):
    """A failure whose message is written for the user."""


@dataclass(frozen=True)
class Agent:
    id: str
    label: str
    description: str  # what the router reads to choose it
    # (history, message, chat id) -> (model, text) pieces of the reply, with Events between them
    reply: Callable[[list[BaseMessage], str, uuid.UUID], Iterator[tuple[str, str] | Event]]


def today():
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


def chat_reply(history, content, chat_id=None):
    system = prompt("chat").replace("{today}", today())
    yield from stream_chain([SystemMessage(system), *history, HumanMessage(content)])


# --- the search agent ---

SEARCH_RESULTS = 6  # sources per answer, numbered [1]..[6]
READ_PAGES = 3  # the top results are read past their snippet
PAGE_CHARS = 1500
READ_SECONDS = 8  # a slow page falls back to its snippet rather than holding up the answer
SEARCH_HISTORY_CHARS = 4000  # sources take most of the token budget


class SearchQueries(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=2)


def search_queries(history, content):
    """The model writes one or two queries, resolving "it" and "that one" from the conversation. A question searched
    as typed brings back noise ("who won…" matched a page on the South Korean won), so this runs for first messages
    too. If the call fails the message itself is searched."""
    turns = "\n".join(f"{'User' if isinstance(m, HumanMessage) else 'Assistant'}: {m.content[:500]}"
                      for m in history[-4:])
    try:
        made = ask_llm(SearchQueries, prompt("search_queries").replace("{today}", today()),
                       f"Conversation so far:\n{turns or '(none)'}\n\nNew message:\n{content}")
        return [q.strip()[:200] for q in made.queries if q.strip()][:2] or [content[:200]]
    except Exception:
        log.exception("writing search queries failed; searching the message")
        return [content[:200]]


def read_page(url):
    # fetch_http checks every request, redirects included, so a result can't point the server at a private address.
    return web.visible_text(fetch_http(url, allowed=web.is_public))


def find_sources(queries, pool):
    """Results from each query in turn, without repeats. An error from some queries is survivable; from all of them
    it means the search service is down."""
    futures = [pool.submit(web.search, q, SEARCH_RESULTS) for q in queries]
    lists = [f.result() for f in futures if not f.exception()]
    if not lists:
        log.error("web search failed: %s", futures[0].exception())
        raise ReplyError("Web search isn't available right now. Try again in a minute, or ask the Chat agent.")
    sources, seen = [], set()
    for hit in chain.from_iterable(zip_longest(*lists)):
        if hit and hit["url"].lower().startswith(("https://", "http://")) and hit["url"] not in seen \
                and len(sources) < SEARCH_RESULTS:
            seen.add(hit["url"])
            sources.append({"title": hit["title"].strip() or hit["url"], "url": hit["url"], "text": hit["snippet"]})
    return sources


def read_sources(sources, queries, pool):
    """Adds the parts of the top pages around the query words to their snippets, in place."""
    focus = sorted({w for q in queries for w in re.findall(r"\w{4,}", q.lower())})
    pages = {pool.submit(read_page, s["url"]): s for s in sources[:READ_PAGES]}
    done, _ = wait(pages, timeout=READ_SECONDS)
    for future in done:
        if not future.exception() and (text := web.excerpt(future.result(), focus, PAGE_CHARS)):
            pages[future]["text"] = f"{pages[future]['text']}\n{text}".strip()


def search_reply(history, content, chat_id=None):
    queries = search_queries(history, content)
    yield Event("status", {"text": f"Searching the web for “{queries[0]}”"})
    pool = ThreadPoolExecutor(max_workers=READ_PAGES + 2)
    try:
        sources = find_sources(queries, pool)
        if sources:
            yield Event("status", {"text": f"Reading {min(len(sources), READ_PAGES)} of {len(sources)} results"})
            read_sources(sources, queries, pool)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # a page still loading is abandoned, not waited for
    yield Event("sources", {"sources": [{"title": s["title"], "url": s["url"]} for s in sources]})
    numbered = "\n\n".join(f"[{n}] {s['title']}\n{s['url']}\n{s['text']}" for n, s in enumerate(sources, 1))
    question = f"Web sources:\n\n{numbered or '(The search found nothing.)'}\n\nQuestion: {content}"
    system = prompt("search").replace("{today}", today())
    yield from stream_chain([SystemMessage(system), *recent(history, SEARCH_HISTORY_CHARS), HumanMessage(question)])


AGENTS = {a.id: a for a in [
    Agent("chat", "Chat", "General conversation: explanations, advice, writing, brainstorming and questions that "
          "don't depend on recent events.", chat_reply),
    Agent("search", "Search", "Answers from the web with cited sources: news, recent events, prices, releases, "
          "schedules, sports, weather, and facts that may have changed or should be checked.", search_reply),
    Agent("code", "Code", "Writes, runs and fixes code: programs, scripts, websites and small apps in any common "
          "language, kept in a workspace for this conversation; also changes or explains code it wrote.", coding_reply),
]}


def route(content: str, requested: str, history: Sequence[BaseMessage] = (), previous: str | None = None) -> str:
    """The agent the user picked, else the only one, else the model's pick. A failed routing call falls back to chat
    rather than failing the message. The last two turns and the agent that wrote the last reply go along, so a
    follow-up ("and in Delhi?") stays with its agent."""
    if requested != "auto":
        return requested
    if len(AGENTS) == 1:
        return next(iter(AGENTS))
    choice = create_model("Route", agent=(Literal[tuple(AGENTS)], ...))
    agents = "\n".join(f"- `{a.id}`: {a.description}" for a in AGENTS.values())
    speaker = {"human": "User", "ai": f"Assistant ({previous or 'chat'} agent)"}
    earlier = "\n".join(f"{speaker[m.type]}: {m.content[:300]}" for m in history[-2:])
    try:
        return ask_llm(choice, prompt("router").replace("{agents}", agents),
                       (f"Earlier in the conversation:\n{earlier}\n\n" if earlier else "") + f"Message:\n{content}").agent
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
            "model": message.model, "status": message.status, "sources": message.sources,
            "activity": message.activity,
            "created_at": message.created_at.isoformat()}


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
    Workspace(chat_id).delete()
    return Response(status_code=204)


# --- the Code agent's workspace ---

@router.get("/chats/{chat_id}/files")
def list_files(chat_id: uuid.UUID):
    with SessionLocal() as db:
        owned(db, chat_id)
    return Workspace(chat_id).files()


@router.get("/chats/{chat_id}/files/{path:path}")
def read_file(chat_id: uuid.UUID, path: str):
    """A file's text, or `content: null` for a binary file."""
    with SessionLocal() as db:
        owned(db, chat_id)
    try:
        data = Workspace(chat_id).read(path)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404, "File not found")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError:
        content = None
    return {"path": path, "size": len(data), "content": content}


@router.get("/chats/{chat_id}/workspace.zip")
def download_workspace(chat_id: uuid.UUID):
    with SessionLocal() as db:
        title = owned(db, chat_id).title
    workspace = Workspace(chat_id)
    files = workspace.files()
    if not files:
        raise HTTPException(404, "The workspace is empty")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for f in files:
            archive.writestr(f["path"], workspace.read(f["path"]))
    name = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "workspace"
    return Response(buffer.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}.zip"'})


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
    return "The assistant couldn't reply. Try again."


@router.post("/chats/{chat_id}/messages")
def send_message(chat_id: uuid.UUID, body: SendIn):
    if body.agent != "auto" and body.agent not in AGENTS:
        raise HTTPException(422, f"Unknown agent {body.agent}")
    with SessionLocal() as db:
        chat = owned(db, chat_id, lock=True)
        enforce_message_limit(db)
        past = history(db, chat_id)
        previous = db.scalar(select(ChatMessage.agent).where(ChatMessage.chat_id == chat_id, ChatMessage.role == "assistant")
                             .order_by(ChatMessage.created_at.desc()).limit(1))
        if chat.title == NEW_TITLE and not past:
            chat.title = " ".join(body.content.split())[:60]
        user = ChatMessage(chat_id=chat_id, role="user", content=body.content, status="complete")
        db.add(user)
        chat.updated_at = func.now()
        db.commit()
        user_out = message_out(user)
    agent = route(body.content, body.agent, past, previous)

    def events():
        parts, model, sources, activity, status, error = [], None, None, [], "streaming", None
        yield sse("start", {"agent": agent, "user_message": user_out})
        try:
            for item in AGENTS[agent].reply(past, body.content, chat_id):
                if isinstance(item, Event):
                    if item.name == "sources":
                        sources = item.data["sources"]
                    elif item.name == "activity":
                        activity.append(item.data)
                    yield sse(item.name, item.data)
                    continue
                model, text = item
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
                                    model=model, status=status, sources=sources,
                                    activity=activity or None)
                db.add(saved)
                db.execute(Chat.__table__.update().where(Chat.id == chat_id).values(updated_at=func.now()))
                db.commit()
        yield sse("done" if status == "complete" else "error", {"message": message_out(saved), "error": error})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
