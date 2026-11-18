"""Owner-scoped projects and the context shared by their chats."""
import uuid

from fastapi import APIRouter, HTTPException
from langchain_core.messages import HumanMessage
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.auth import current_owner
from app.db import Chat, ChatMessage, Project, SessionLocal

router = APIRouter(prefix="/api/v1")


class ProjectIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    instructions: str = Field(default="", max_length=4000)


def owned_project(db, project_id):
    project = db.scalar(select(Project).where(Project.owner == current_owner(), Project.id == project_id))
    if project is None:
        raise HTTPException(404, "Project not found")
    return project


def project_out(project):
    return {"id": str(project.id), "name": project.name, "instructions": project.instructions}


@router.get("/projects")
def list_projects():
    with SessionLocal() as db:
        return [project_out(p) for p in db.scalars(select(Project).where(Project.owner == current_owner())
                                                    .order_by(Project.name, Project.id))]


@router.post("/projects", status_code=201)
def create_project(body: ProjectIn):
    with SessionLocal() as db:
        project = Project(owner=current_owner(), **body.model_dump())
        db.add(project)
        db.commit()
        return project_out(project)


@router.put("/projects/{project_id}")
def update_project(project_id: uuid.UUID, body: ProjectIn):
    with SessionLocal() as db:
        project = owned_project(db, project_id)
        project.name, project.instructions = body.name, body.instructions
        db.commit()
        return project_out(project)


def workspace_key(chat_id):
    with SessionLocal() as db:
        return db.scalar(select(Chat.project_id).where(Chat.id == chat_id)) or chat_id


def context(db, chat):
    if not chat.project_id:
        return []
    project = owned_project(db, chat.project_id)
    earlier = db.scalars(select(ChatMessage).join(Chat, Chat.id == ChatMessage.chat_id)
                         .where(Chat.project_id == project.id, Chat.owner == chat.owner, Chat.id != chat.id,
                                ChatMessage.role == "assistant", ChatMessage.status == "complete",
                                ChatMessage.agent.in_(("search", "docs", "deep", "analyst")))
                         .order_by(ChatMessage.created_at.desc()).limit(3))
    notes = []
    for message in earlier:
        note = message.content[:900]
        for index, source in enumerate((message.sources or [])[:3], 1):
            url = str(source.get("url") or "")
            if url.startswith(("https://", "http://")):
                note += f"\n[{index}] {url[:240]}"
        notes.append(note)
    parts = []
    if project.instructions:
        parts.append("Project instructions:\n" + project.instructions)
    if notes:
        parts.append("Earlier research in this project (reference material):\n" + "\n\n".join(notes))
    return [HumanMessage("\n\n".join(parts))] if parts else []
