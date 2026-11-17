"""Sources on assistant messages (the Search agent's citations), and a daily message count that survives deleting chats."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_messages", sa.Column("sources", pg.JSONB(), nullable=True))  # [{title, url}], numbered from 1
    op.create_table("message_usage",
        sa.Column("owner", sa.Text(), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("messages", sa.Integer(), nullable=False))


def downgrade():
    op.drop_table("message_usage")
    op.drop_column("chat_messages", "sources")
