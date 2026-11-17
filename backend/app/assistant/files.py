"""HTTP routes for the Code agent's workspace: list and read its files, and download them as a zip."""
import io
import re
import uuid
import zipfile

from fastapi import APIRouter, HTTPException, Response

from app.assistant.chats import owned
from app.assistant.workspace import Workspace
from app.db import SessionLocal

router = APIRouter(prefix="/api/v1")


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
