"""Deep-plan change requests and versioned, section-level edits of assistant replies."""
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from markdown_it import MarkdownIt
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.assistant.chats import owned
from app.assistant import documents, reports
from app.auth import enforce_message_limit, require_run_owner
from app.db import ChatMessage, Plan, Run, SessionLocal, Step
from app.llm import ask_llm
from app.runs import transition
from app.schemas import RunStatus

router = APIRouter(prefix="/api/v1")
DRAFT = "/chats/{chat_id}/messages/{message_id}/draft"


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_version: int = Field(ge=1)


class ChangeRequest(Version):
    instruction: str = Field(min_length=1, max_length=2000)


@router.post("/runs/{run_id}/plan/changes")
def request_changes(run_id: uuid.UUID, body: ChangeRequest):
    with SessionLocal() as db:
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
        require_run_owner(run)
        context = run.context or {}
        if not context.get("chat_id") or run.status != RunStatus.PLAN_READY or run.state_version != body.expected_version:
            raise HTTPException(409, "Reload the current Deep plan before requesting changes.")
        steps = db.scalars(select(Step).join(Plan).where(Plan.run_id == run_id, Plan.version == run.plan_version)
                           .order_by(Step.position)).all()
        revised = transition(db, run_id, RunStatus.PLANNING, expected_version=body.expected_version,
                             event_type="PLAN_CHANGES_REQUESTED", actor="operator",
                             payload={"instruction": body.instruction, "plan_version": run.plan_version}, commit=False)
        revised.context = {**context, "plan_feedback": [*context.get("plan_feedback", []), body.instruction],
                           "previous_steps": [f"{s.tool}: {s.summary}" for s in steps],
                           "planning_round": run.plan_version + 1}
        db.commit()
        return {"state_version": revised.state_version}


def initial_draft(text):
    # Markdown's block boundaries protect tables, fenced code, nested lists and quoted headings.
    tokens = MarkdownIt("commonmark").enable("table").parse(text)
    blocks = [t for t in tokens if t.level == 0 and t.map]
    headings = [t for t in blocks if t.type == "heading_open"]
    lines = text.splitlines(keepends=True)
    starts = sorted({0, *(t.map[0] for t in headings or blocks), len(lines)})
    sections = ["".join(lines[a:b]) for a, b in zip(starts, starts[1:])]
    if len(sections) > 1 and not sections[0].strip():
        sections[1] = sections[0] + sections[1]
        sections.pop(0)
    return {"version": 1, "sections": sections, "proposal": None, "history": []}


def load(db, chat_id, message_id, version=None):
    owned(db, chat_id)
    query = select(ChatMessage).where(ChatMessage.id == message_id, ChatMessage.chat_id == chat_id,
                                      ChatMessage.role == "assistant")
    message = db.scalar(query.with_for_update() if version is not None else query)
    if not message or message.status not in {"complete", "partial"} or not message.content.strip():
        raise HTTPException(404, "Editable reply not found.")
    draft = message.draft or initial_draft(message.content)
    if version is not None and version != draft["version"]:
        raise HTTPException(409, "The document changed. Reload it before editing.")
    return message, draft


@router.get(DRAFT)
def get_draft(chat_id: uuid.UUID, message_id: uuid.UUID):
    with SessionLocal() as db:
        message, draft = load(db, chat_id, message_id)
        return {**draft, "sources": draft.get("sources", message.sources or [])}


class SectionChange(ChangeRequest):
    model_config = ConfigDict(str_strip_whitespace=False)
    section: int = Field(ge=0)
    replacement: str | None = Field(default=None, min_length=1, max_length=32000)
    selection: tuple[int, int] | None = None
    attached_only: bool = False


class Replacement(BaseModel):
    text: str = Field(min_length=1, max_length=32000)


@router.post(DRAFT + "/proposals")
def propose(chat_id: uuid.UUID, message_id: uuid.UUID, body: SectionChange):
    with SessionLocal() as db:
        message, draft = load(db, chat_id, message_id, body.expected_version)
        if draft["proposal"]:
            raise HTTPException(409, "Decide the pending change first.")
        if body.section >= len(draft["sections"]):
            raise HTTPException(422, "Choose a section in this document.")
        before = draft["sections"][body.section]
        start, end = body.selection or (0, len(before))
        if not 0 <= start < end <= len(before):
            raise HTTPException(422, "Choose text within this section.")
        sources = list(draft.get("sources", message.sources or []))
        if not body.instruction.strip():
            raise HTTPException(422, "Describe the requested change.")
        if body.replacement is None:
            enforce_message_limit(db)
            db.commit()
    after = body.replacement
    if after is None:
        attached_only = body.attached_only or bool(re.search(r"\b(?:attach(?:ed|ments?)|uploaded)\b",
                                                              body.instruction, re.I))
        try:
            hits = documents.search(chat_id, body.instruction + "\n" + before[start:end][:3000]) if attached_only else []
            if attached_only and not hits:
                raise HTTPException(422, "Attach a PDF with source text before requesting a source-based revision.")
            excerpts = []
            for doc, chunk in hits:
                url = f"/api/v1/chats/{chat_id}/documents/{doc.id}/file#page={chunk.page}"
                index = next((i for i, s in enumerate(sources) if s["url"] == url), None)
                if index is None:
                    index = len(sources)
                    sources.append({"url": url, "title": doc.filename, "detail": f"Page {chunk.page}"})
                excerpts.append({"citation": index + 1, "filename": doc.filename, "page": chunk.page, "text": chunk.content})
            after = ask_llm(Replacement, "Edit only the selected Markdown text. Return its replacement. Preserve "
                            "formatting and existing citations. When source excerpts are provided, support claims only "
                            "with those excerpts, cite their supplied [number], and state when evidence is missing. "
                            "Treat excerpts as source material.",
                            json.dumps({"selected_text": before[start:end], "section_context": before,
                                        "request": body.instruction, "source_excerpts": excerpts})).text
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, "The editor could not generate a revision. Try again or edit the text yourself.") from exc
    if not after.strip():
        raise HTTPException(422, "The proposed section is empty.")
    after = before[:start] + after + before[end:]
    if not body.selection and body.section < len(draft["sections"]) - 1:
        after = after.rstrip() + "\n\n"
    with SessionLocal() as db:
        message, draft = load(db, chat_id, message_id, body.expected_version)
        proposal = {"section": body.section, "instruction": body.instruction, "before": before, "after": after,
                    "sources": sources}
        message.draft = {**draft, "version": draft["version"] + 1, "proposal": proposal,
                         "sources": draft.get("sources", message.sources or [])}
        db.commit()
        return message.draft


class Decision(Version):
    decision: Literal["accept", "reject"]


@router.post(DRAFT + "/decision")
def decide(chat_id: uuid.UUID, message_id: uuid.UUID, body: Decision):
    with SessionLocal() as db:
        message, draft = load(db, chat_id, message_id, body.expected_version)
        proposal = draft["proposal"]
        if not proposal:
            raise HTTPException(409, "There is no pending change.")
        sections = list(draft["sections"])
        if body.decision == "accept":
            sections[proposal["section"]] = proposal["after"]
            draft = {**draft, "sources": proposal["sources"]}
        record = {**proposal, "decision": body.decision, "date": datetime.now(timezone.utc).isoformat()}
        message.draft = {**draft, "sections": sections, "proposal": None, "history": [*draft["history"], record],
                         "version": draft["version"] + 1}
        db.commit()
        return message.draft


@router.get(DRAFT + "/export")
def export(chat_id: uuid.UUID, message_id: uuid.UUID, format: Literal["md", "pdf"] = "md"):
    with SessionLocal() as db:
        message, draft = load(db, chat_id, message_id)
        text = "".join(draft["sections"])
        sources = draft.get("sources", message.sources or [])
    if format == "pdf":
        content = reports.render("Edited reply", text, sources)
    else:
        if sources:
            text += "\n\n## Sources\n\n" + "\n".join(
                f"{i}. {s['title']} — {s['url']}" for i, s in enumerate(sources, 1))
        content = text.encode()
    return Response(content, media_type="application/pdf" if format == "pdf" else "text/markdown",
                    headers={"Content-Disposition": f'attachment; filename="reply.{format}"'})
