"""Documents attached to a chat: reading a PDF, splitting it into passages, and finding the passages that answer a
question.

A PDF is read once, when it is attached: its text is split into passages of about CHUNK_WORDS words that never cross
a page (so every passage has one page to cite), each passage is turned into a vector by a small local embedding model
(fastembed), and the passages and vectors are stored in Postgres (pgvector). A question is turned into a vector the
same way and the closest passages are returned. The PDF itself is kept on disk so a citation can open it at its page.
"""
import hashlib
import logging
import os
import re
import shutil
import uuid
from functools import cache
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.assistant import pdf_text
from app.db import Chat, Document, DocumentChunk, SessionLocal

log = logging.getLogger(__name__)
DATA = Path(__file__).resolve().parents[3] / "data"
DOCUMENTS = Path(os.environ.get("DOCUMENTS_DIR") or DATA / "documents")
MODELS = Path(os.environ.get("EMBEDDING_CACHE_DIR") or DATA / "models")
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"  # 384 dimensions, ~67 MB, downloaded once into MODELS
MAX_BYTES = 20_000_000
MAX_PAGES = 300
MAX_TEXT_CHARS = 3_000_000  # all pages together; a long book is ~1.5 million
READ_SECONDS = 60
MAX_DOCUMENTS = 10  # per chat
CHUNK_WORDS = 180  # ~1,100 characters
OVERLAP_WORDS = 30  # so a sentence cut at a passage boundary is whole in one of the two


class DocumentError(ValueError):
    """A document that can't be used, with a message written for the user."""


# --- reading and splitting ---

def read_pdf(data: bytes) -> tuple[int, list[tuple[int, str]]]:
    """The page count, and each page's text as (page number from 1, text). Pages without text are left out. The
    reading itself happens in a separate process with time and memory limits (pdf_text.py)."""
    if not data.startswith(b"%PDF-"):
        raise DocumentError("That file isn't a PDF.")
    try:
        count, pages = pdf_text.read(data, MAX_PAGES, MAX_TEXT_CHARS, READ_SECONDS)
    except pdf_text.Unreadable as exc:
        raise DocumentError(str(exc))
    pages = [(n, text) for n, text in pages if text.strip()]
    if not pages:
        raise DocumentError("That PDF has no text to read. It may be scanned pages, which aren't supported yet.")
    return count, pages


def split(pages: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Passages of about CHUNK_WORDS words as (page, text), overlapping by OVERLAP_WORDS, never crossing a page."""
    passages = []
    for page, text in pages:
        words = re.sub(r"-\n(\w)", r"\1", text).split()  # rejoin words hyphenated across a line break
        step = CHUNK_WORDS - OVERLAP_WORDS
        for start in range(0, max(len(words) - OVERLAP_WORDS, 1), step):
            passages.append((page, " ".join(words[start:start + CHUNK_WORDS])))
    return passages


# --- embeddings ---

@cache
def _model():
    from fastembed import TextEmbedding  # imported here: loading onnxruntime is slow and only this needs it
    return TextEmbedding(EMBEDDING_MODEL, cache_dir=str(MODELS))


def embed(texts: list[str]) -> list[list[float]]:
    return [vector.tolist() for vector in _model().embed(texts)]


def embed_query(text: str) -> list[float]:
    """A question is embedded with the model's query prefix, which matches it better to passages."""
    return next(iter(_model().query_embed([text]))).tolist()


# --- storing and searching ---

def pdf_path(document: Document) -> Path:
    return DOCUMENTS / str(document.project_id or document.chat_id) / f"{document.id}.pdf"


def scope(db, chat_id):
    project_id = db.scalar(select(Chat.project_id).where(Chat.id == chat_id))
    return Document.project_id == project_id if project_id else Document.chat_id == chat_id


def existing(chat_id: uuid.UUID, fingerprint: str) -> Document | None:
    with SessionLocal() as db:
        return db.scalar(select(Document).where(scope(db, chat_id), Document.sha256 == fingerprint))


def add(chat_id: uuid.UUID, filename: str, data: bytes) -> tuple[Document, bool]:
    """Reads, splits, embeds and stores a PDF, returning it and True; DocumentError if it can't be used. A PDF the
    chat already has (the same bytes, whatever its name) isn't read again: that document comes back with False."""
    if len(data) > MAX_BYTES:
        raise DocumentError(f"That PDF is over {MAX_BYTES // 1_000_000} MB.")
    fingerprint = hashlib.sha256(data).hexdigest()
    if found := existing(chat_id, fingerprint):
        return found, False
    page_count, pages = read_pdf(data)
    passages = split(pages)
    vectors = embed([text for _, text in passages])
    with SessionLocal() as db:
        count = db.scalar(select(func.count()).select_from(Document).where(scope(db, chat_id))) or 0
        if count >= MAX_DOCUMENTS:
            raise DocumentError(f"A chat can hold {MAX_DOCUMENTS} documents. Remove one to attach another.")
        name = re.sub(r"[\x00-\x1f/\\]", "", filename).strip()[:200] or "document.pdf"
        project_id = db.scalar(select(Chat.project_id).where(Chat.id == chat_id))
        document = Document(project_id=project_id, chat_id=None if project_id else chat_id, filename=name, pages=page_count, size=len(data), sha256=fingerprint)
        db.add(document)
        try:
            db.flush()
        except IntegrityError:  # the same PDF, attached twice at once: the other upload stored it first
            db.rollback()
            return existing(chat_id, fingerprint), False
        db.add_all(DocumentChunk(document_id=document.id, page=page, content=text, embedding=vector)
                   for (page, text), vector in zip(passages, vectors))
        path = pdf_path(document)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        db.commit()
    log.info("indexed %s: %d pages, %d passages", name, len(pages), len(passages))
    return document, True


def listed(chat_id: uuid.UUID) -> list[Document]:
    with SessionLocal() as db:
        return list(db.scalars(select(Document).where(scope(db, chat_id)).order_by(Document.created_at)))


def opening(document_id: uuid.UUID, chars: int = 160) -> str:
    """The start of a document's text, which usually says what it is."""
    with SessionLocal() as db:
        first = db.scalar(select(DocumentChunk.content).where(DocumentChunk.document_id == document_id)
                          .order_by(DocumentChunk.id).limit(1))
    text = " ".join((first or "").split())
    return text if len(text) <= chars else text[:chars].rsplit(" ", 1)[0] + "…"


def remove(chat_id: uuid.UUID, document_id: uuid.UUID) -> bool:
    with SessionLocal() as db:
        document = db.scalar(select(Document).where(Document.id == document_id, scope(db, chat_id)))
        if document is None:
            return False
        db.delete(document)  # its passages go with it (ON DELETE CASCADE)
        db.commit()
    pdf_path(document).unlink(missing_ok=True)
    return True


def remove_all(chat_id: uuid.UUID):
    """The files of a deleted chat (its rows went with the chat)."""
    shutil.rmtree(DOCUMENTS / str(chat_id), ignore_errors=True)


def search(chat_id: uuid.UUID, question: str, k: int = 6) -> list[tuple[Document, DocumentChunk]]:
    """The k passages in the chat's documents closest in meaning to `question`, closest first."""
    vector = embed_query(question)
    with SessionLocal() as db:
        rows = db.execute(select(Document, DocumentChunk).join(DocumentChunk, DocumentChunk.document_id == Document.id)
                          .where(scope(db, chat_id))
                          .order_by(DocumentChunk.embedding.cosine_distance(vector)).limit(k))
        return [(document, chunk) for document, chunk in rows]
