"""archive and trash for projects and files

archived_at: set aside, read-only, can be brought back. deleted_at: in the trash; the hourly
cleanup removes it for good after 30 days. A name in the trash can be used again, so file names
only have to be unique among files that aren't deleted.

Revision ID: d4b9e2a7c5f1
Revises: c3f8a1d6e2b9
Create Date: 2026-12-22
"""
import sqlalchemy as sa
from alembic import op

revision = "d4b9e2a7c5f1"
down_revision = "c3f8a1d6e2b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("projects", "artifacts"):
        op.add_column(table, sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        op.add_column(table, sa.Column("deleted_by", sa.Uuid(), sa.ForeignKey("users.id", name=f"fk_{table}_deleted_by"), nullable=True))
    op.drop_constraint("uq_artifact_name", "artifacts", type_="unique")
    op.create_index("uq_artifact_name", "artifacts", ["project_id", "name"], unique=True, postgresql_where=sa.text("deleted_at IS NULL"))


def downgrade() -> None:
    # Two files with one name can exist when one is in the trash; the old layout can't hold that.
    op.execute("DELETE FROM artifacts WHERE deleted_at IS NOT NULL")
    op.drop_index("uq_artifact_name", table_name="artifacts")
    op.create_unique_constraint("uq_artifact_name", "artifacts", ["project_id", "name"])
    for table in ("artifacts", "projects"):
        op.drop_constraint(f"fk_{table}_deleted_by", table, type_="foreignkey")
        for c in ("deleted_by", "deleted_at", "archived_at"):
            op.drop_column(table, c)
