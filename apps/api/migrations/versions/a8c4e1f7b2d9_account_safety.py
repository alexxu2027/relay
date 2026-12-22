"""two-step sign-in, confirmed emails, one-time account links

Revision ID: a8c4e1f7b2d9
Revises: f1b6d8e4a3c7
Create Date: 2026-12-22
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a8c4e1f7b2d9"
down_revision = "f1b6d8e4a3c7"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)
ID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_secret", sa.String(64), nullable=True))
    op.add_column("users", sa.Column("two_step_since", TS, nullable=True))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger(), nullable=True))
    op.add_column("users", sa.Column("recovery_codes", postgresql.JSONB(), nullable=True))
    op.add_column("users", sa.Column("email_confirmed_at", TS, nullable=True))
    # Accounts made before this, or while Relay sends no email, are never asked.
    op.add_column("users", sa.Column("confirm_email", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "account_links",
        sa.Column("id", ID, primary_key=True),
        sa.Column("user_id", ID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("used_at", TS, nullable=True),
        sa.CheckConstraint("kind in ('login','reset','confirm')", name="ck_account_link_kind"),
    )
    op.create_index("ix_account_links_user_id", "account_links", ["user_id"])


def downgrade() -> None:
    op.drop_table("account_links")
    for c in ("confirm_email", "email_confirmed_at", "recovery_codes", "totp_last_step", "two_step_since", "totp_secret"):
        op.drop_column("users", c)
