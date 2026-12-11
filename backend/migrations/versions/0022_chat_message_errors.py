"""Why an assistant reply failed, kept with the message so the reason survives a reload."""
from alembic import op
import sqlalchemy as sa

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_messages", sa.Column("error", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("chat_messages", "error")
