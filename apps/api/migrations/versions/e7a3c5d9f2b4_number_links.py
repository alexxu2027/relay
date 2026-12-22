"""number links: the model cell a person confirmed for a number in a document

Revision ID: e7a3c5d9f2b4
Revises: d4b9e2a7c5f1
Create Date: 2026-12-22
"""
import sqlalchemy as sa
from alembic import op

revision = "e7a3c5d9f2b4"
down_revision = "d4b9e2a7c5f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "number_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("model_id", sa.Uuid(), nullable=True),
        sa.Column("cell", sa.String(300), nullable=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("confirmed_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id", "artifact_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE", name="fk_link_document"),
        sa.ForeignKeyConstraint(["project_id", "model_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE", name="fk_link_model"),
        sa.UniqueConstraint("artifact_id", "key", name="uq_number_link"),
    )


def downgrade() -> None:
    op.drop_table("number_links")
