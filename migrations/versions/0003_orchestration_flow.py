"""Durable plans, approvals, and delivery records.

Revision ID: 0003
Revises: 0002
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID, insert

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Two installations used revision 0002 before the branches were integrated.
    # Add only missing objects so both layouts converge without losing records.
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("runs")}
    for column in (
        sa.Column("plan", JSONB),
        sa.Column("plan_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("lease_owner", sa.Text()),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
    ):
        if column.name not in columns:
            op.add_column("runs", column)
    if "lease_expires_at" in columns:
        bind.execute(sa.text("UPDATE runs SET lease_until = lease_expires_at WHERE lease_until IS NULL"))

    def create_table(name, *args):
        if not sa.inspect(bind).has_table(name):
            op.create_table(name, *args)

    op.drop_constraint("runs_status_valid", "runs", type_="check")
    statuses = (
        "CREATED", "PLANNING", "PLAN_READY", "EXECUTING", "AWAITING_APPROVAL",
        "COMPLETED", "PLANNING_FAILED", "EXECUTION_FAILED", "REJECTED", "ABORTED",
    )
    op.create_check_constraint("runs_status_valid", "runs", f"status IN {statuses}")
    create_table(
        "tool_registry",
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("argument_schema", JSONB, nullable=False),
        sa.Column("requires_approval", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
    )
    registry = sa.table(
        "tool_registry", sa.column("name", sa.Text()), sa.column("description", sa.Text()),
        sa.column("argument_schema", JSONB), sa.column("requires_approval", sa.Boolean()),
        sa.column("active", sa.Boolean()),
    )
    bind.execute(insert(registry).values([
        {"name": "text.echo", "description": "Return the given text without external effects.",
         "argument_schema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
         "requires_approval": False, "active": True},
        {"name": "inbox.send", "description": "Send one approved message to the local inbox.",
         "argument_schema": {"type": "object", "properties": {"message": {"type": "string"}}, "required": ["message"]},
         "requires_approval": True, "active": True},
    ]).on_conflict_do_nothing(index_elements=["name"]))

    create_table(
        "plans",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False, unique=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    create_table(
        "steps",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("plan_id", UUID(as_uuid=True), sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("tool", sa.Text(), sa.ForeignKey("tool_registry.name"), nullable=False),
        sa.Column("arguments", JSONB, nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="PENDING"),
        sa.Column("result", JSONB),
        sa.Column("error", sa.Text()),
        sa.UniqueConstraint("run_id", "position", name="uq_steps_run_position"),
    )
    create_table(
        "decisions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("state_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    create_table(
        "approvals",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("step_id", UUID(as_uuid=True), sa.ForeignKey("steps.id"), nullable=False, unique=True),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
    )
    create_table(
        "outbox",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_id", UUID(as_uuid=True), sa.ForeignKey("runs.id"), nullable=False),
        sa.Column("step_id", UUID(as_uuid=True), sa.ForeignKey("steps.id"), nullable=False, unique=True),
        sa.Column("approval_id", UUID(as_uuid=True), sa.ForeignKey("approvals.id"), nullable=False, unique=True),
        sa.Column("delivery_key", UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
    )
    create_table(
        "inbox_deliveries",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("delivery_key", UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("run_id", UUID(as_uuid=True), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("outbox")}
    if "ix_outbox_ready" not in indexes:
        op.create_index("ix_outbox_ready", "outbox", ["status", "next_attempt_at"])

    # Materialize plans produced by the upstream planning-only worker.
    bind.execute(sa.text("""
        INSERT INTO plans (run_id, summary, model, created_at)
        SELECT r.id, COALESCE(r.plan->>'summary', 'Imported saved plan'), 'legacy', r.updated_at
        FROM runs r WHERE r.plan IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM plans p WHERE p.run_id = r.id)
    """))
    bind.execute(sa.text("""
        INSERT INTO steps (plan_id, run_id, position, summary, tool, arguments, status)
        SELECT p.id, r.id, s.position, s.item->>'purpose',
               CASE WHEN s.item->>'tool' = 'echo' THEN 'text.echo' ELSE s.item->>'tool' END,
               s.item->'args', 'PENDING'
        FROM runs r JOIN plans p ON p.run_id = r.id,
             jsonb_array_elements(r.plan->'steps') WITH ORDINALITY AS s(item, position)
        WHERE r.plan IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM steps old WHERE old.run_id = r.id)
    """))
    # Keep the upstream run-level plan API consistent with normalized plan rows.
    bind.execute(sa.text("""
        UPDATE runs r SET plan = jsonb_build_object(
            'summary', p.summary,
            'steps', (SELECT COALESCE(jsonb_agg(jsonb_build_object(
                'id', 's' || s.position, 'purpose', s.summary, 'tool', s.tool,
                'args', s.arguments, 'depends_on', '[]'::jsonb
            ) ORDER BY s.position), '[]'::jsonb) FROM steps s WHERE s.run_id = r.id)
        ), plan_version = GREATEST(r.plan_version, 1)
        FROM plans p WHERE p.run_id = r.id AND r.plan IS NULL
    """))


def downgrade() -> None:
    op.drop_index("ix_outbox_ready", table_name="outbox")
    for table in ("inbox_deliveries", "outbox", "approvals", "decisions", "steps", "plans", "tool_registry"):
        op.drop_table(table)
    op.drop_constraint("runs_status_valid", "runs", type_="check")
    statuses = (
        "CREATED", "PLANNING", "PLAN_READY", "EXECUTING", "COMPLETED",
        "PLANNING_FAILED", "EXECUTION_FAILED", "REJECTED", "ABORTED",
    )
    op.create_check_constraint("runs_status_valid", "runs", f"status IN {statuses}")
