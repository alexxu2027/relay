"""notes in the project log (Workbench UI)

People can post plain notes to the shared session. A note is a log item of kind "note",
recorded as accepted straight away because a person wrote it on purpose.

Revision ID: b7d3e9f1c2a4
Revises: a6c1d2e3f4b5
Create Date: 2026-12-10
"""
from alembic import op

revision = "b7d3e9f1c2a4"
down_revision = "a6c1d2e3f4b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_log_kind", "log_items", type_="check")
    op.create_check_constraint("ck_log_kind", "log_items", "kind in ('finding','decision','open_item','note')")


def downgrade() -> None:
    # Notes have no older equivalent; keep their text as accepted findings.
    op.execute("update log_items set kind = 'finding' where kind = 'note'")
    op.drop_constraint("ck_log_kind", "log_items", type_="check")
    op.create_check_constraint("ck_log_kind", "log_items", "kind in ('finding','decision','open_item')")
