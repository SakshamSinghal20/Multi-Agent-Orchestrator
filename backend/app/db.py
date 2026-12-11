import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, ForeignKey, Identity, Integer, Text, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from app.config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class WorkerHeartbeat(Base):
    __tablename__ = 'worker_heartbeats'
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    seen_at: Mapped[datetime] = mapped_column()


# The schema itself is owned by Alembic (migrations/). These classes only map it.
class Run(Base):
    __tablename__ = "runs"
    # Fetch server-set columns (id, timestamps) via RETURNING, so they're readable right after commit.
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    owner: Mapped[str] = mapped_column(Text)
    goal: Mapped[str] = mapped_column(Text)
    context: Mapped[dict] = mapped_column(JSONB, server_default="{}")
    status: Mapped[str] = mapped_column(Text)
    state_version: Mapped[int] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    plan_version: Mapped[int] = mapped_column(Integer, server_default="0")  # the current plans.version
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_until: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class AuditEvent(Base):
    __tablename__ = "audit_events"

    sequence: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), server_default=func.gen_random_uuid())
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    event_type: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSONB)
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ToolRegistry(Base):
    __tablename__ = "tool_registry"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    description: Mapped[str] = mapped_column(Text)
    argument_schema: Mapped[dict] = mapped_column(JSONB)
    requires_approval: Mapped[bool] = mapped_column(Boolean)
    active: Mapped[bool] = mapped_column(Boolean)


class Plan(Base):
    __tablename__ = "plans"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    version: Mapped[int] = mapped_column(Integer)  # one row per (run, version): a replan adds a row
    summary: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    requirements: Mapped[dict | None] = mapped_column(JSONB)  # from the requirement agent; null on older plans
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    steps: Mapped[list["Step"]] = relationship(order_by="Step.position")


class Step(Base):
    __tablename__ = "steps"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plans.id"))
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    position: Mapped[int] = mapped_column(Integer)
    step_key: Mapped[str] = mapped_column(Text)  # the plan's step id, which depends_on refers to
    depends_on: Mapped[list] = mapped_column(JSONB, server_default="[]")
    summary: Mapped[str] = mapped_column(Text)
    tool: Mapped[str] = mapped_column(Text)
    arguments: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    step_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), unique=True)  # one email per step
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    to_address: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    sent_at: Mapped[datetime | None]
    attempted_at: Mapped[datetime | None]  # durable reservation before SMTP; no automatic resend after this point


class PreferenceProfile(Base):
    __tablename__ = "preference_profiles"
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class RequirementRevision(Base):
    __tablename__ = "requirement_revisions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    version: Mapped[int] = mapped_column(Integer)
    base_plan_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)
    goal: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    requirements: Mapped[dict] = mapped_column(JSONB)
    source_plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plans.id"))
    child_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id"))
    refresh_prices: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ChatTurn(Base):
    __tablename__ = "chat_turns"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runs.id"))
    client_message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text, server_default="")
    status: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSONB, server_default="[]")
    plan_version: Mapped[int] = mapped_column(Integer)
    revision_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("requirement_revisions.id"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    owner: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    instructions: Mapped[str] = mapped_column(Text, server_default="")


class Chat(Base):
    """An assistant conversation. Separate from ChatTurn, which is a follow-up question about one research run."""
    __tablename__ = "chats"
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id"))
    __mapper_args__ = {"eager_defaults": True}
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    owner: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __mapper_args__ = {"eager_defaults": True}
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    chat_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(Text)  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    agent: Mapped[str | None] = mapped_column(Text)  # which agent answered
    model: Mapped[str | None] = mapped_column(Text)  # which model in the chain answered
    status: Mapped[str] = mapped_column(Text)  # complete | partial (stopped or broke mid-reply) | failed | running
    sources: Mapped[list | None] = mapped_column(JSONB)  # [{title, url}] the reply cites as [1], [2], ...
    activity: Mapped[list | None] = mapped_column(JSONB)  # the Code agent's tool steps [{tool, target, ok, detail}]
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))  # a Deep mode run
    report: Mapped[dict | None] = mapped_column(JSONB)  # {title, pages}: a Deep mode answer that comes as a PDF
    draft: Mapped[dict | None] = mapped_column(JSONB, deferred=True)  # loaded only in the reply editor
    error: Mapped[str | None] = mapped_column(Text)  # why a failed or broken reply stopped, as the reader sees it
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Document(Base):
    """A PDF attached to a chat. The file itself is kept on disk (DOCUMENTS_DIR); its text is in document_chunks."""
    __tablename__ = "documents"
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("projects.id"))
    __mapper_args__ = {"eager_defaults": True}
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    chat_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(Text)
    pages: Mapped[int] = mapped_column(Integer)
    size: Mapped[int] = mapped_column(Integer)  # bytes
    sha256: Mapped[str] = mapped_column(Text)  # the file's fingerprint; unique per chat
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DocumentChunk(Base):
    """One passage of a document, from a single page, with its embedding for search by meaning."""
    __tablename__ = "document_chunks"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    page: Mapped[int] = mapped_column(Integer)  # from 1
    content: Mapped[str] = mapped_column(Text)
    embedding = mapped_column(Vector(384))


class MessageUsage(Base):
    """Messages sent per account per day, for the daily limit; kept when chats are deleted."""
    __tablename__ = "message_usage"
    owner: Mapped[str] = mapped_column(Text, primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    messages: Mapped[int] = mapped_column(Integer)
