"""plans is the one plan store, one row per (run, version); runs.plan is dropped

Revision ID: 0006
Revises: 0005
Create Date: 2026-09-30
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("plans", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.drop_constraint("plans_run_id_key", "plans", type_="unique")
    op.create_unique_constraint("uq_plans_run_version", "plans", ["run_id", "version"])

    op.add_column("steps", sa.Column("step_key", sa.Text()))
    op.add_column("steps", sa.Column("depends_on", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))
    # Keep each step's id and dependencies from the runs.plan JSON before it's dropped.
    op.execute("""
        UPDATE steps s SET step_key = e.item->>'id', depends_on = COALESCE(e.item->'depends_on', '[]'::jsonb)
        FROM runs r, jsonb_array_elements(r.plan->'steps') WITH ORDINALITY AS e(item, position)
        WHERE s.run_id = r.id AND s.position = e.position AND r.plan IS NOT NULL
    """)
    op.execute("UPDATE steps SET step_key = 's' || position WHERE step_key IS NULL")
    op.alter_column("steps", "step_key", nullable=False)
    op.drop_constraint("uq_steps_run_position", "steps", type_="unique")
    op.create_unique_constraint("uq_steps_plan_position", "steps", ["plan_id", "position"])
    op.create_unique_constraint("uq_steps_plan_key", "steps", ["plan_id", "step_key"])

    op.drop_column("runs", "plan")


def downgrade() -> None:
    op.add_column("runs", sa.Column("plan", JSONB))
    op.execute("""
        UPDATE runs r SET plan = jsonb_build_object(
            'summary', p.summary,
            'steps', (SELECT COALESCE(jsonb_agg(jsonb_build_object(
                'id', s.step_key, 'purpose', s.summary, 'tool', s.tool,
                'args', s.arguments, 'depends_on', s.depends_on
            ) ORDER BY s.position), '[]'::jsonb) FROM steps s WHERE s.plan_id = p.id)
        )
        FROM plans p WHERE p.run_id = r.id AND p.version = r.plan_version
    """)
    op.drop_constraint("uq_steps_plan_key", "steps", type_="unique")
    op.drop_constraint("uq_steps_plan_position", "steps", type_="unique")
    op.create_unique_constraint("uq_steps_run_position", "steps", ["run_id", "position"])
    op.drop_column("steps", "depends_on")
    op.drop_column("steps", "step_key")
    op.drop_constraint("uq_plans_run_version", "plans", type_="unique")
    op.create_unique_constraint("plans_run_id_key", "plans", ["run_id"])
    op.drop_column("plans", "version")
