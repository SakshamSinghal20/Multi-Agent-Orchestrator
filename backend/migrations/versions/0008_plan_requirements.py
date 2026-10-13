"""plans.requirements: what the requirement agent worked out, confirmed with the plan

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-12
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("plans", sa.Column("requirements", JSONB))


def downgrade() -> None:
    op.drop_column("plans", "requirements")
