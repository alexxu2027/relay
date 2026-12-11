"""agree or discuss on saved versions (shared-session step 2)

Adds artifact_versions.review (JSON): who agreed with a version, and which log items an AI
save said it replaces. Null for every existing version, which means "nothing recorded".

Revision ID: c3f8a1d6e2b9
Revises: b7d3e9f1c2a4
Create Date: 2026-12-10
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c3f8a1d6e2b9"
down_revision = "b7d3e9f1c2a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artifact_versions", sa.Column("review", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("artifact_versions", "review")
