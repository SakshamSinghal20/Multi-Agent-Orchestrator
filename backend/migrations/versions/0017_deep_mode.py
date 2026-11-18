"""Deep mode: a chat message can stand for a run of the planner, showing its plan and, when it ends, its answer."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("chat_messages", sa.Column("run_id", pg.UUID(as_uuid=True),
                                             sa.ForeignKey("runs.id", ondelete="SET NULL"), nullable=True))
    op.create_index("ix_chat_messages_run", "chat_messages", ["run_id"])
    # running: the run is still going; its answer replaces the content when it ends.
    op.drop_constraint("ck_chat_messages_status", "chat_messages", type_="check")
    op.create_check_constraint("ck_chat_messages_status", "chat_messages",
                               "status IN ('complete', 'partial', 'failed', 'running')")


def downgrade():
    op.execute("UPDATE chat_messages SET status = 'failed' WHERE status = 'running'")
    op.drop_constraint("ck_chat_messages_status", "chat_messages", type_="check")
    op.create_check_constraint("ck_chat_messages_status", "chat_messages",
                               "status IN ('complete', 'partial', 'failed')")
    op.drop_index("ix_chat_messages_run", table_name="chat_messages")
    op.drop_column("chat_messages", "run_id")
