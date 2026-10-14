"""Reserve an SMTP delivery attempt durably before sending.

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("attempted_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("notifications", "attempted_at")
