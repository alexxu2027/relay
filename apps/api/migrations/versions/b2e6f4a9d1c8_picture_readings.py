"""picture readings: the numbers an AI read off a picture in a document

Revision ID: b2e6f4a9d1c8
Revises: a8c4e1f7b2d9
Create Date: 2026-12-24
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b2e6f4a9d1c8"
down_revision = "a8c4e1f7b2d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "picture_readings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("picture", sa.String(64), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("numbers", postgresql.JSONB(), nullable=False),
        sa.Column("unreadable", sa.Text(), nullable=False),
        sa.Column("read_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("read_via", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "artifact_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE", name="fk_reading_document"),
        sa.UniqueConstraint("artifact_id", "picture", name="uq_picture_reading"),
    )


def downgrade() -> None:
    op.drop_table("picture_readings")
