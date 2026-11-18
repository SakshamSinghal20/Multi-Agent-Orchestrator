"""HTTP routes for a chat's files: the Code agent's workspace (list, read, download as a zip), the documents
attached for the Docs agent (attach, list, open, remove), and any reply as a PDF report."""
import io
import re
import uuid
import zipfile

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import select
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse

from app.assistant import documents, reports
from app.assistant.chats import owned
from app.assistant.workspace import Workspace
from app.db import ChatMessage, SessionLocal

router = APIRouter(prefix="/api/v1")


@router.get("/chats/{chat_id}/files")
def list_files(chat_id: uuid.UUID):
    with SessionLocal() as db:
        chat = owned(db, chat_id)
        key = chat.project_id or chat.id
    return Workspace(key).files()


@router.get("/chats/{chat_id}/files/{path:path}")
def read_file(chat_id: uuid.UUID, path: str):
    """A file's text, or `content: null` for a binary file."""
    with SessionLocal() as db:
        chat = owned(db, chat_id)
        key = chat.project_id or chat.id
    try:
        data = Workspace(key).read(path)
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
        chat = owned(db, chat_id)
        title = chat.title
        key = chat.project_id or chat.id
    workspace = Workspace(key)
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


# --- documents ---

def document_out(document):
    return {"id": str(document.id), "filename": document.filename, "pages": document.pages, "size": document.size,
            "created_at": document.created_at.isoformat()}


@router.get("/chats/{chat_id}/documents")
def list_documents(chat_id: uuid.UUID):
    with SessionLocal() as db:
        owned(db, chat_id)
    return [document_out(d) for d in documents.listed(chat_id)]


@router.post("/chats/{chat_id}/documents", status_code=201)
async def attach_document(chat_id: uuid.UUID, request: Request):
    """Multipart with one `file`. It is read and indexed before this returns (a few seconds for a long PDF): 201.
    A PDF the chat already has comes back as it is, without being read again: 200."""
    with SessionLocal() as db:
        owned(db, chat_id)
    # Checked before the body is read, so an oversized upload is refused without being stored anywhere.
    length = request.headers.get("content-length")
    if length is None:
        raise HTTPException(411, "Uploads need a Content-Length")
    if int(length) > documents.MAX_BYTES + 100_000:
        raise HTTPException(413, f"That file is over {documents.MAX_BYTES // 1_000_000} MB.")
    form = await request.form(max_files=1, max_fields=1)
    upload = form.get("file")
    if upload is None or isinstance(upload, str):
        raise HTTPException(422, "Attach a file in the `file` field.")
    data = await upload.read(documents.MAX_BYTES + 1)
    try:
        document, created = await run_in_threadpool(documents.add, chat_id, upload.filename or "document.pdf", data)
    except documents.DocumentError as exc:
        raise HTTPException(413 if "MB" in str(exc) else 422, str(exc))
    return JSONResponse(document_out(document), status_code=201 if created else 200)


@router.get("/chats/{chat_id}/documents/{document_id}/file")
def open_document(chat_id: uuid.UUID, document_id: uuid.UUID):
    """The PDF itself, shown in the browser; a citation links here with #page=N."""
    with SessionLocal() as db:
        owned(db, chat_id)
    document = next((d for d in documents.listed(chat_id) if d.id == document_id), None)
    if document is None or not documents.pdf_path(document).is_file():
        raise HTTPException(404, "Document not found")
    return FileResponse(documents.pdf_path(document), media_type="application/pdf", filename=document.filename,
                        content_disposition_type="inline", headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/chats/{chat_id}/documents/{document_id}", status_code=204)
def remove_document(chat_id: uuid.UUID, document_id: uuid.UUID):
    with SessionLocal() as db:
        owned(db, chat_id)
    if not documents.remove(chat_id, document_id):
        raise HTTPException(404, "Document not found")
    return Response(status_code=204)


# --- a reply as a PDF ---

@router.get("/chats/{chat_id}/messages/{message_id}/pdf")
def reply_pdf(chat_id: uuid.UUID, message_id: uuid.UUID, download: bool = False):
    """A finished reply printed as a PDF report, shown in the browser or (download=true) saved. Its title is the
    Deep mode report's, else the question it answers."""
    with SessionLocal() as db:
        owned(db, chat_id)
        message = db.scalar(select(ChatMessage).where(ChatMessage.id == message_id, ChatMessage.chat_id == chat_id,
                                                      ChatMessage.role == "assistant"))
        if message is None or message.status == "running" or not message.content.strip():
            raise HTTPException(404, "There's no finished reply to print")
        question = db.scalar(select(ChatMessage.content).where(
            ChatMessage.chat_id == chat_id, ChatMessage.role == "user", ChatMessage.created_at <= message.created_at)
            .order_by(ChatMessage.created_at.desc()).limit(1)) or ""
    title = (message.report or {}).get("title") or " ".join(question.split())[:90] or "Report"
    target = reports.pdf_for(chat_id, message.id, title, message.content, message.sources or [])
    return FileResponse(target, media_type="application/pdf", filename=reports.filename(title),
                        content_disposition_type="attachment" if download else "inline",
                        headers={"X-Content-Type-Options": "nosniff"})
