"""Database tables. Every project-owned table carries project_id, and references between
project-owned rows use composite (project_id, id) foreign keys so a row can never point
into another project (ADR 0018)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> uuid.UUID:
    return uuid.uuid4()


class Base(DeclarativeBase):
    pass


TS = DateTime(timezone=True)
ID = UUID(as_uuid=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    # Two-step sign-in is on once two_step_since is set; a secret alone means setup was started.
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    two_step_since: Mapped[datetime | None] = mapped_column(TS)
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    recovery_codes: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))  # SHA-256 hashes, unused ones only
    email_confirmed_at: Mapped[datetime | None] = mapped_column(TS)
    confirm_email: Mapped[bool] = mapped_column(Boolean, default=False)  # must confirm before signing in


class AccountLink(Base):
    """One-time links and the pause between password and code. Only a hash is stored."""

    __tablename__ = "account_links"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # login | reset | confirm
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)
    __table_args__ = (CheckConstraint("kind in ('login','reset','confirm')", name="ck_account_link_kind"),)


class AuthToken(Base):
    """Sessions (web/API login) and access tokens (connector, folder helper).
    Only a SHA-256 hash of the token is stored."""

    __tablename__ = "auth_tokens"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(10))  # session | access
    name: Mapped[str] = mapped_column(String(100), default="")
    project_id: Mapped[uuid.UUID | None] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"))
    can_write: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS)
    last_used_at: Mapped[datetime | None] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)
    __table_args__ = (
        CheckConstraint("kind in ('session','access')", name="ck_token_kind"),
        CheckConstraint("kind = 'session' or project_id is not null", name="ck_access_token_scoped"),
    )


class Workspace(Base):
    """A team. Every project belongs to exactly one workspace. Each person gets a personal
    workspace at sign-up (S6)."""

    __tablename__ = "workspaces"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    personal: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class WorkspaceMember(Base):
    """owner and admin act as project owner on every project in the workspace.
    member sees the project list only and needs a project role to see contents."""

    __tablename__ = "workspace_members"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(10))
    joined_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    __table_args__ = (CheckConstraint("role in ('owner','admin','member')", name="ck_workspace_role"),)


class WorkspaceInvite(Base):
    __tablename__ = "workspace_invites"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(10))
    created_by: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)
    used_by: Mapped[uuid.UUID | None] = mapped_column(ID, ForeignKey("users.id"))
    __table_args__ = (CheckConstraint("role in ('admin','member')", name="ck_workspace_invite_role"),)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    workspace_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("workspaces.id"), index=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    revision: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    archived_at: Mapped[datetime | None] = mapped_column(TS)  # read-only until brought back
    deleted_at: Mapped[datetime | None] = mapped_column(TS)  # in the trash; removed for good later
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(ID, ForeignKey("users.id"))


class ProjectMember(Base):
    __tablename__ = "project_members"
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(10))  # owner | editor | viewer
    joined_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    __table_args__ = (CheckConstraint("role in ('owner','editor','viewer')", name="ck_member_role"),)


class Invite(Base):
    __tablename__ = "invites"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(10))
    created_by: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)
    used_by: Mapped[uuid.UUID | None] = mapped_column(ID, ForeignKey("users.id"))
    __table_args__ = (CheckConstraint("role in ('editor','viewer')", name="ck_invite_role"),)


class Artifact(Base):
    """A logical file in a project (e.g. 'Model.xlsx'). Versions are immutable."""

    __tablename__ = "artifacts"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    current_version: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    archived_at: Mapped[datetime | None] = mapped_column(TS)  # out of the list, checks and AI reads
    ready_check: Mapped[dict | None] = mapped_column(JSONB)  # the last "ready to send" result, see readiness.py
    deleted_at: Mapped[datetime | None] = mapped_column(TS)
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(ID, ForeignKey("users.id"))
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_artifact_tenant"),
        # A name in the trash can be used again.
        Index("uq_artifact_name", "project_id", "name", unique=True, postgresql_where=text("deleted_at IS NULL")),
    )


class ArtifactVersion(Base):
    __tablename__ = "artifact_versions"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(ID)
    artifact_id: Mapped[uuid.UUID] = mapped_column(ID)
    version: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(BigInteger)
    storage_key: Mapped[str] = mapped_column(String(200))
    uploaded_by: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    uploaded_via: Mapped[str] = mapped_column(String(20), default="web")  # web | api | sync | connector
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    analysis_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|done|failed|skipped
    analysis: Mapped[dict | None] = mapped_column(JSONB)
    analysis_error: Mapped[str | None] = mapped_column(Text)
    # {"agreed": [{"user_id", "name", "at"}], "replaces": [log item ids]}; None = nothing recorded
    review: Mapped[dict | None] = mapped_column(JSONB)
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "artifact_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE"
        ),
        UniqueConstraint("artifact_id", "version", name="uq_artifact_version"),
        UniqueConstraint("project_id", "id", name="uq_version_tenant"),
    )


class LogItem(Base):
    """Project log: findings, decisions and open items. Changes are revisioned."""

    __tablename__ = "log_items"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)  # human-friendly per-project number
    kind: Mapped[str] = mapped_column(String(12))  # finding | decision | open_item
    status: Mapped[str] = mapped_column(String(10))  # draft | accepted | rejected | open | resolved
    text: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, default="")
    author_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    via: Mapped[str] = mapped_column(String(20), default="web")  # web | api | connector | system
    source: Mapped[dict | None] = mapped_column(JSONB)  # e.g. {"artifact": ..., "version": 2, "locator": ...}
    item_revision: Mapped[int] = mapped_column(Integer, default=1)
    project_revision: Mapped[int] = mapped_column(BigInteger)
    review_reason: Mapped[str] = mapped_column(Text, default="")
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ID, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    __table_args__ = (
        UniqueConstraint("project_id", "id", name="uq_log_tenant"),
        UniqueConstraint("project_id", "number", name="uq_log_number"),
        CheckConstraint("kind in ('finding','decision','open_item','note')", name="ck_log_kind"),
        CheckConstraint("status in ('draft','accepted','rejected','open','resolved')", name="ck_log_status"),
    )


class LogItemHistory(Base):
    __tablename__ = "log_item_history"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ID)
    item_id: Mapped[uuid.UUID] = mapped_column(ID)
    item_revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10))
    text: Mapped[str] = mapped_column(Text)
    changed_by: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    note: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "item_id"], ["log_items.project_id", "log_items.id"], ondelete="CASCADE"),
    )


class Event(Base):
    """One row per project change. seq equals the project revision after the change.
    Holds references only, never file or note contents."""

    __tablename__ = "events"
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    type: Mapped[str] = mapped_column(String(50))
    actor_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    via: Mapped[str] = mapped_column(String(20))
    ref_type: Mapped[str] = mapped_column(String(20), default="")
    ref_id: Mapped[str] = mapped_column(String(64), default="")
    summary: Mapped[str] = mapped_column(String(300), default="")
    at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_keys"
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    actor_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    action: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    payload_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class EditingClaim(Base):
    """'I am editing this file' markers, so collaborators don't edit the same file at once."""

    __tablename__ = "editing_claims"
    project_id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True)
    artifact_id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"))
    since: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS)
    __table_args__ = (
        ForeignKeyConstraint(
            ["project_id", "artifact_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE"
        ),
    )


class OAuthClient(Base):
    """An OAuth client (e.g. an AI host) registered via dynamic client registration."""

    __tablename__ = "oauth_clients"
    client_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    info: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class OAuthPending(Base):
    """An authorization request waiting for the user's consent."""

    __tablename__ = "oauth_pending"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the request handle
    client_id: Mapped[str] = mapped_column(String(100), ForeignKey("oauth_clients.client_id", ondelete="CASCADE"))
    params: Mapped[dict] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = mapped_column(TS)


class OAuthCode(Base):
    __tablename__ = "oauth_codes"
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(100), ForeignKey("oauth_clients.client_id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"))
    can_write: Mapped[bool] = mapped_column(Boolean, default=False)
    params: Mapped[dict] = mapped_column(JSONB)  # code_challenge, redirect_uri, scopes, resource
    expires_at: Mapped[datetime] = mapped_column(TS)
    used_at: Mapped[datetime | None] = mapped_column(TS)


class OAuthRefreshToken(Base):
    __tablename__ = "oauth_refresh_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(100), ForeignKey("oauth_clients.client_id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"))
    can_write: Mapped[bool] = mapped_column(Boolean, default=False)
    resource: Mapped[str | None] = mapped_column(String(500))
    access_token_id: Mapped[uuid.UUID | None] = mapped_column(ID, ForeignKey("auth_tokens.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(TS)
    revoked_at: Mapped[datetime | None] = mapped_column(TS)


class ContextReceipt(Base):
    """Record that someone (or their AI) retrieved project context at a given revision.
    Not a claim about what the AI actually read."""

    __tablename__ = "context_receipts"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id", ondelete="CASCADE"))
    via: Mapped[str] = mapped_column(String(20))
    revision: Mapped[int] = mapped_column(BigInteger)
    at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class PictureReading(Base):
    """The numbers somebody's AI read off one picture in a document. `picture` stands for the exact
    picture, so a reading carries over to later versions until the picture is replaced."""

    __tablename__ = "picture_readings"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(ID)
    artifact_id: Mapped[uuid.UUID] = mapped_column(ID)
    picture: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text, default="")
    numbers: Mapped[list] = mapped_column(JSONB)  # [{"text", "label", "period"}]
    unreadable: Mapped[str] = mapped_column(Text, default="")  # what the AI couldn't read, in words
    read_by: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    read_via: Mapped[str] = mapped_column(String(20), default="connector")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "artifact_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE"),
        UniqueConstraint("artifact_id", "picture", name="uq_picture_reading"),
    )


class NumberLink(Base):
    """The model cell a person confirmed for a number in a document. No cell: not from a model.
    `key` stands for the words around the number, so it carries over to later versions."""

    __tablename__ = "number_links"
    id: Mapped[uuid.UUID] = mapped_column(ID, primary_key=True, default=new_id)
    project_id: Mapped[uuid.UUID] = mapped_column(ID)
    artifact_id: Mapped[uuid.UUID] = mapped_column(ID)
    key: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[uuid.UUID | None] = mapped_column(ID)
    cell: Mapped[str | None] = mapped_column(String(300))
    label: Mapped[str] = mapped_column(Text, default="")
    confirmed_by: Mapped[uuid.UUID] = mapped_column(ID, ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "artifact_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["project_id", "model_id"], ["artifacts.project_id", "artifacts.id"], ondelete="CASCADE"),
        UniqueConstraint("artifact_id", "key", name="uq_number_link"),
    )
