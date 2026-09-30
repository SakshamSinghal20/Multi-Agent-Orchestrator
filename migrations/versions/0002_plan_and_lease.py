"""runs: plan, plan_version and the worker lease

Revision ID: 0002
Revises: 0001
Create Date: 2026-09-30
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# LangGraph's checkpoint tables are not created here: PostgresSaver.setup() uses CREATE INDEX CONCURRENTLY,
# which can't run inside a migration's transaction. The worker calls setup() at startup (idempotent).


def upgrade() -> None:
    op.add_column("runs", sa.Column("plan", JSONB))
    op.add_column("runs", sa.Column("plan_version", sa.Integer, nullable=False, server_default="0"))
    op.add_column("runs", sa.Column("lease_owner", sa.Text))
    op.add_column("runs", sa.Column("lease_until", sa.DateTime(timezone=True)))


def downgrade() -> None:
    for column in ("lease_until", "lease_owner", "plan_version", "plan"):
        op.drop_column("runs", column)
