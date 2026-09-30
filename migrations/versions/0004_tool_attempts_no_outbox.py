"""steps.attempts; drop outbox (tools are called with the step id as their idempotency key)

Revision ID: 0004
Revises: 0003
Create Date: 2026-09-30
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("steps", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.drop_table("outbox")  # drops ix_outbox_ready with it


def downgrade() -> None:
    op.create_table(
        "outbox",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("step_id", UUID(as_uuid=True), sa.ForeignKey("steps.id"), nullable=False, unique=True),
        sa.Column("approval_id", UUID(as_uuid=True), sa.ForeignKey("approvals.id"), nullable=False, unique=True),
        sa.Column("delivery_key", UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_outbox_ready", "outbox", ["status", "next_attempt_at"])
    op.drop_column("steps", "attempts")
