"""Persist worker readiness independently of active runs."""
from alembic import op
import sqlalchemy as sa
revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None
def upgrade():
    op.create_table('worker_heartbeats', sa.Column('id', sa.Text(), primary_key=True),
                    sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False))
def downgrade():
    op.drop_table('worker_heartbeats')
