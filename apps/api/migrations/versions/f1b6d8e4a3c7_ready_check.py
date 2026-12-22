"""the last "ready to send" check, kept on the document

Revision ID: f1b6d8e4a3c7
Revises: e7a3c5d9f2b4
Create Date: 2026-12-22
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "f1b6d8e4a3c7"
down_revision = "e7a3c5d9f2b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("ready_check", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("artifacts", "ready_check")
