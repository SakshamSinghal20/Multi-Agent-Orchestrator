"""A Deep mode answer that comes with a PDF report records the report's title and length on its message."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_messages", sa.Column("report", pg.JSONB(), nullable=True))  # {title, pages}


def downgrade():
    op.drop_column("chat_messages", "report")
