"""Persist local preferences, versioned revision proposals and grounded conversation turns."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("runs", sa.Column("context", pg.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.create_table("preference_profiles", sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False), sa.Column("data", pg.JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("requirement_revisions",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_id", pg.UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False), sa.Column("base_plan_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False), sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False), sa.Column("requirements", pg.JSONB(), nullable=False),
        sa.Column("source_plan_id", pg.UUID(as_uuid=True), sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("child_run_id", pg.UUID(as_uuid=True), sa.ForeignKey("runs.id")),
        sa.Column("refresh_prices", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("run_id", "version", name="uq_revision_run_version"))
    op.create_table("chat_turns",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_id", pg.UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("client_message_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("question", sa.Text(), nullable=False), sa.Column("answer", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.Text(), nullable=False), sa.Column("citations", pg.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("plan_version", sa.Integer(), nullable=False),
        sa.Column("revision_id", pg.UUID(as_uuid=True), sa.ForeignKey("requirement_revisions.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("run_id", "client_message_id", name="uq_chat_client_message"))


def downgrade():
    op.drop_table("chat_turns")
    op.drop_table("requirement_revisions")
    op.drop_table("preference_profiles")
    op.drop_column("runs", "context")
