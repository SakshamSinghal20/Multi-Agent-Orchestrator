"""Recurring checks against a saved retailer listing."""
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE price_watches (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
            name text NOT NULL, store text NOT NULL, url text NOT NULL,
            target numeric NOT NULL CHECK(target > 0),
            hours integer NOT NULL CHECK(hours BETWEEN 1 AND 168),
            active boolean NOT NULL DEFAULT true,
            below boolean NOT NULL DEFAULT false,
            next_check timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX price_watches_due ON price_watches(next_check) WHERE active")
    op.execute("""
        CREATE TABLE price_checks (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            watch_id uuid NOT NULL REFERENCES price_watches(id) ON DELETE CASCADE,
            checked_at timestamptz NOT NULL DEFAULT now(),
            price numeric, alerted boolean NOT NULL, outcome text NOT NULL
        )
    """)
    op.execute("CREATE INDEX price_checks_history ON price_checks(watch_id, id DESC)")


def downgrade():
    op.drop_table("price_checks")
    op.drop_table("price_watches")
