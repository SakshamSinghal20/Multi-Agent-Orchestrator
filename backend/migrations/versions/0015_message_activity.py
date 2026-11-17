"""The Code agent's tool steps on assistant messages."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_messages", sa.Column("activity", pg.JSONB(), nullable=True))  # [{tool, target, ok, detail}]


def downgrade():
    op.drop_column("chat_messages", "activity")
