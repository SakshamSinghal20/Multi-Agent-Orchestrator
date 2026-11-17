"""Self-service sign-up, Google sign-in, and assistant chats with their messages."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    # Google-only accounts have no password. email_verified records whether the address was proven (by Google);
    # a self-registered address is unproven until then.
    op.alter_column("accounts", "password_hash", nullable=True)
    op.add_column("accounts", sa.Column("google_sub", sa.Text(), nullable=True, unique=True))
    op.add_column("accounts", sa.Column("name", sa.Text(), nullable=True))
    op.add_column("accounts", sa.Column("email_verified", sa.Boolean(), nullable=False, server_default="false"))
    op.create_table("chats",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index("ix_chats_owner_updated", "chats", ["owner", sa.text("updated_at DESC")])
    op.create_table("chat_messages",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column("chat_id", pg.UUID(as_uuid=True), sa.ForeignKey("chats.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("agent", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        sa.CheckConstraint("status IN ('complete', 'partial', 'failed')", name="ck_chat_messages_status"))
    op.create_index("ix_chat_messages_chat_created", "chat_messages", ["chat_id", "created_at"])


def downgrade():
    op.drop_table("chat_messages")
    op.drop_table("chats")
    op.drop_column("accounts", "email_verified")
    op.drop_column("accounts", "name")
    op.drop_column("accounts", "google_sub")
    op.execute("DELETE FROM accounts WHERE password_hash IS NULL")
    op.alter_column("accounts", "password_hash", nullable=False)
