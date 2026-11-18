"""Editable copies of assistant replies."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_messages", sa.Column("draft", JSONB(), nullable=True))


def downgrade():
    op.drop_column("chat_messages", "draft")
