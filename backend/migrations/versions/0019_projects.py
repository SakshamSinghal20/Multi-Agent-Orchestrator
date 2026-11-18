"""Projects own shared workspaces and documents across chats."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("projects",
        sa.Column("id", pg.UUID(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column("owner", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False, server_default=""))
    op.create_index("ix_projects_owner", "projects", ["owner"])
    for table in ("chats", "documents"):
        op.add_column(table, sa.Column("project_id", pg.UUID(), sa.ForeignKey("projects.id")))
        op.create_index("ix_" + table + "_project", table, ["project_id"])
    op.alter_column("documents", "chat_id", nullable=True)
    op.create_check_constraint("ck_documents_scope", "documents", "(chat_id IS NULL) <> (project_id IS NULL)")
    op.create_unique_constraint("uq_documents_project_sha256", "documents", ["project_id", "sha256"])


def downgrade():
    op.drop_constraint("uq_documents_project_sha256", "documents")
    op.drop_constraint("ck_documents_scope", "documents")
    op.execute("DELETE FROM documents WHERE chat_id IS NULL")
    op.alter_column("documents", "chat_id", nullable=False)
    for table in ("documents", "chats"):
        op.drop_index("ix_" + table + "_project", table_name=table)
        op.drop_column(table, "project_id")
    op.drop_table("projects")
