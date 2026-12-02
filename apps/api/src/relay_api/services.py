"""Domain logic. Every entry point takes an Actor and checks access here, in one place.
The HTTP API, web pages and MCP connector all call these functions (ADR 0018)."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from . import security
from .errors import PROJECT_NOT_FOUND, Conflict, Forbidden, Invalid, NotFound, QuotaExceeded, TooLarge, TooMany, Unauthorized
from .models import (
    Artifact,
    ArtifactVersion,
    AuthToken,
    ContextReceipt,
    EditingClaim,
    Event,
    IdempotencyRecord,
    Invite,
    LogItem,
    LogItemHistory,
    Project,
    ProjectMember,
    User,
    utcnow,
)
from .storage import Storage

ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
MAX_TEXT = 5000
EDIT_CLAIM_HOURS = 8


@dataclass(frozen=True)
class Actor:
    user: User
    via: str  # web | api | connector | sync
    token: AuthToken

    @property
    def is_person_session(self) -> bool:
        return self.token.kind == "session"


def _uuid(value: Any, what: str = "id") -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise NotFound(PROJECT_NOT_FOUND if what == "project" else f"{what.capitalize()} not found.")


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z") if dt else None


# ---------------------------------------------------------------- accounts


def signup(db: Session, email: str, password: str, display_name: str) -> User:
    email = (email or "").strip().lower()
    display_name = (display_name or "").strip()[:100]
    if not EMAIL_RE.match(email):
        raise Invalid("Enter a valid email address.")
    if len(password or "") < 10:
        raise Invalid("Password must be at least 10 characters.")
    if not display_name:
        raise Invalid("Enter a display name.")
    if db.scalar(select(User.id).where(User.email == email)):
        raise Conflict("An account with this email already exists.")
    user = User(email=email, display_name=display_name, password_hash=security.hash_password(password))
    db.add(user)
    db.flush()
    return user


def login(db: Session, email: str, password: str, days: int, guard=None) -> tuple[str, AuthToken]:
    """guard: an optional LoginGuard. While an email is locked, even a correct password is
    refused, with the same message whether or not the account exists."""
    if guard is not None:
        wait = guard.locked_for(email)
        if wait:
            minutes = max(1, -(-int(wait) // 60))
            raise TooMany(f"Too many failed sign-ins for this email. Try again in {minutes} minutes.", int(wait) + 1)
    user = db.scalar(select(User).where(User.email == (email or "").strip().lower()))
    if user is None:
        security.verify_password(password or "", security.DUMMY_HASH)  # same timing either way
        if guard is not None:
            guard.failed(email)
        raise Unauthorized("Email or password is incorrect.")
    if not security.verify_password(password or "", user.password_hash):
        if guard is not None:
            guard.failed(email)
        raise Unauthorized("Email or password is incorrect.")
    if guard is not None:
        guard.succeeded(email)
    raw = security.new_token("session")
    tok = AuthToken(
        user_id=user.id,
        token_hash=security.token_hash(raw),
        kind="session",
        name="login",
        expires_at=utcnow() + timedelta(days=days),
    )
    db.add(tok)
    db.flush()
    return raw, tok


def authenticate(db: Session, raw_token: str | None, via: str) -> Actor:
    if not raw_token:
        raise Unauthorized("Sign in required.")
    tok = db.scalar(select(AuthToken).where(AuthToken.token_hash == security.token_hash(raw_token)))
    now = utcnow()
    if tok is None or tok.revoked_at is not None or tok.expires_at <= now:
        raise Unauthorized("Token is invalid, expired or revoked.")
    if tok.last_used_at is None or now - tok.last_used_at > timedelta(seconds=60):
        tok.last_used_at = now
    user = db.get(User, tok.user_id)
    if tok.kind == "access" and via == "web":
        via = "api"
    return Actor(user=user, via=via, token=tok)


def logout(db: Session, actor: Actor) -> None:
    actor.token.revoked_at = utcnow()


def create_access_token(
    db: Session, actor: Actor, project_id: Any, name: str, can_write: bool, days: int
) -> tuple[str, AuthToken]:
    if not actor.is_person_session:
        raise Forbidden("Access tokens can only be created by a signed-in person.")
    project, role = _membership(db, actor, project_id, "read")
    if can_write and ROLE_RANK[role] < ROLE_RANK["editor"]:
        raise Forbidden("Viewers can only create read-only tokens.")
    raw = security.new_token("access")
    tok = AuthToken(
        user_id=actor.user.id,
        token_hash=security.token_hash(raw),
        kind="access",
        name=(name or "access token").strip()[:100],
        project_id=project.id,
        can_write=bool(can_write),
        expires_at=utcnow() + timedelta(days=max(1, min(days, 365))),
    )
    db.add(tok)
    db.flush()
    return raw, tok


def list_access_tokens(db: Session, actor: Actor, project_id: Any) -> list[dict]:
    project, _ = _membership(db, actor, project_id, "read")
    rows = db.scalars(
        select(AuthToken)
        .where(AuthToken.user_id == actor.user.id, AuthToken.kind == "access", AuthToken.project_id == project.id)
        .order_by(AuthToken.created_at.desc())
    ).all()
    return [
        {
            "id": str(t.id),
            "name": t.name,
            "can_write": t.can_write,
            "created_at": _iso(t.created_at),
            "expires_at": _iso(t.expires_at),
            "last_used_at": _iso(t.last_used_at),
            "revoked": t.revoked_at is not None,
        }
        for t in rows
    ]


def revoke_access_token(db: Session, actor: Actor, token_id: Any) -> None:
    tok = db.get(AuthToken, _uuid(token_id, "token"))
    if tok is None or tok.user_id != actor.user.id or tok.kind != "access":
        raise NotFound("Token not found.")
    if actor.token.kind == "access" and actor.token.id != tok.id:
        raise Forbidden("An access token can only revoke itself.")
    if tok.revoked_at is None:
        tok.revoked_at = utcnow()


# ---------------------------------------------------------------- access control


def _membership(db: Session, actor: Actor, project_id: Any, need: str, lock: bool = False) -> tuple[Project, str]:
    """need: read | write | review | owner. Unknown project, non-member, or a token scoped to
    another project all produce the same NotFound, so existence is never revealed."""
    pid = _uuid(project_id, "project")
    if actor.token.kind == "access" and actor.token.project_id != pid:
        raise NotFound(PROJECT_NOT_FOUND)
    role = db.scalar(
        select(ProjectMember.role).where(ProjectMember.project_id == pid, ProjectMember.user_id == actor.user.id)
    )
    if role is None:
        raise NotFound(PROJECT_NOT_FOUND)
    q = select(Project).where(Project.id == pid)
    if lock:
        q = q.with_for_update()
    project = db.scalar(q)
    if project is None:
        raise NotFound(PROJECT_NOT_FOUND)
    if need == "write":
        if ROLE_RANK[role] < ROLE_RANK["editor"]:
            raise Forbidden("Viewers cannot change this project.")
        if actor.token.kind == "access" and not actor.token.can_write:
            raise Forbidden("This token is read-only.")
    elif need == "review":
        if ROLE_RANK[role] < ROLE_RANK["editor"]:
            raise Forbidden("Viewers cannot accept or reject items.")
        if not actor.is_person_session:
            raise Forbidden("Only a signed-in person can accept or reject items, not an AI connector or token.")
    elif need == "owner":
        if role != "owner":
            raise Forbidden("Only the project owner can do this.")
        if not actor.is_person_session:
            raise Forbidden("This needs a signed-in person.")
    return project, role


def _bump(db: Session, project: Project, actor: Actor, type_: str, ref_type: str, ref_id: Any, summary: str) -> int:
    rev = db.execute(
        update(Project).where(Project.id == project.id).values(revision=Project.revision + 1).returning(Project.revision)
    ).scalar_one()
    project.revision = rev
    db.add(
        Event(
            project_id=project.id,
            seq=rev,
            type=type_,
            actor_id=actor.user.id,
            via=actor.via,
            ref_type=ref_type,
            ref_id=str(ref_id),
            summary=summary[:300],
        )
    )
    return rev


def _idempotent(db: Session, actor: Actor, project: Project, action: str, key: str | None, payload: dict):
    """Returns (record_or_None, payload_hash). Raises Invalid if the key was used with different content."""
    if not key:
        return None, None
    key = key.strip()
    if not key or len(key) > 100:
        raise Invalid("Idempotency-Key must be 1 to 100 characters.")
    ph = security.payload_hash(json.dumps(payload, sort_keys=True, default=str).encode())
    rec = db.get(IdempotencyRecord, (project.id, actor.user.id, action, key))
    if rec is not None and rec.payload_hash != ph:
        raise Invalid("This Idempotency-Key was already used with different content.")
    return rec, ph


def _remember(db: Session, actor: Actor, project: Project, action: str, key: str | None, ph: str | None, resp: dict):
    if key and ph:
        db.add(
            IdempotencyRecord(
                project_id=project.id, actor_id=actor.user.id, action=action, key=key.strip(), payload_hash=ph, response=resp
            )
        )


# ---------------------------------------------------------------- projects and members


def create_project(db: Session, actor: Actor, name: str, max_projects: int = 0) -> Project:
    if not actor.is_person_session:
        raise Forbidden("Projects can only be created by a signed-in person.")
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise Invalid("Project name must be 1 to 200 characters.")
    if max_projects:
        # Lock the user's row so two simultaneous creates can't both slip under the cap.
        db.execute(select(User.id).where(User.id == actor.user.id).with_for_update())
        owned = db.scalar(select(func.count()).select_from(Project).where(Project.owner_id == actor.user.id))
        if owned >= max_projects:
            raise QuotaExceeded(f"You can own at most {max_projects} projects.")
    project = Project(name=name, owner_id=actor.user.id, revision=0)
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=actor.user.id, role="owner"))
    db.flush()
    _bump(db, project, actor, "project.created", "project", project.id, f"Project created: {name}")
    return project


def list_projects(db: Session, actor: Actor) -> list[dict]:
    q = (
        select(Project, ProjectMember.role)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.user_id == actor.user.id)
        .order_by(Project.created_at)
    )
    if actor.token.kind == "access":
        q = q.where(Project.id == actor.token.project_id)
    return [
        {"project_id": str(p.id), "name": p.name, "role": role, "revision": p.revision}
        for p, role in db.execute(q).all()
    ]


def create_invite(db: Session, actor: Actor, project_id: Any, role: str, hours: int) -> tuple[str, Invite]:
    project, _ = _membership(db, actor, project_id, "owner")
    if role not in ("editor", "viewer"):
        raise Invalid("Role must be editor or viewer.")
    raw = security.new_token("invite")
    inv = Invite(
        project_id=project.id,
        token_hash=security.token_hash(raw),
        role=role,
        created_by=actor.user.id,
        expires_at=utcnow() + timedelta(hours=hours),
    )
    db.add(inv)
    db.flush()
    return raw, inv


def invite_preview(db: Session, raw_token: str) -> dict:
    inv = db.scalar(select(Invite).where(Invite.token_hash == security.token_hash(raw_token or "")))
    if inv is None or inv.used_at is not None or inv.expires_at <= utcnow():
        raise NotFound("This invite link is invalid, used or expired.")
    project = db.get(Project, inv.project_id)
    inviter = db.get(User, inv.created_by)
    return {"project_name": project.name, "role": inv.role, "invited_by": inviter.display_name}


def accept_invite(db: Session, actor: Actor, raw_token: str) -> dict:
    if not actor.is_person_session:
        raise Forbidden("Invites can only be accepted by a signed-in person.")
    inv = db.scalar(
        select(Invite).where(Invite.token_hash == security.token_hash(raw_token or "")).with_for_update()
    )
    if inv is None or inv.used_at is not None or inv.expires_at <= utcnow():
        raise NotFound("This invite link is invalid, used or expired.")
    project = db.scalar(select(Project).where(Project.id == inv.project_id).with_for_update())
    member = db.get(ProjectMember, (project.id, actor.user.id))
    if member is None:
        db.add(ProjectMember(project_id=project.id, user_id=actor.user.id, role=inv.role))
    elif ROLE_RANK[inv.role] > ROLE_RANK[member.role]:
        member.role = inv.role
    inv.used_at, inv.used_by = utcnow(), actor.user.id
    db.flush()
    _bump(db, project, actor, "member.joined", "user", actor.user.id, f"{actor.user.display_name} joined as {inv.role}")
    return {"project_id": str(project.id), "name": project.name, "role": (member.role if member else inv.role)}


# ---------------------------------------------------------------- files


_BAD_NAME = re.compile(r'[\x00-\x1f<>:"/\\|?*]')


def clean_filename(name: str) -> str:
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    if not name or name in {".", ".."} or len(name) > 255 or _BAD_NAME.search(name):
        raise Invalid("File name is not allowed.")
    if name.startswith("~$"):
        raise Invalid("Office lock files (~$...) are not project files.")
    return name


def upload_version(
    db: Session,
    storage: Storage,
    actor: Actor,
    project_id: Any,
    filename: str,
    data: bytes,
    expected_version: int | None,
    declared_sha256: str | None,
    max_bytes: int,
    note: str = "",
    quota_bytes: int = 0,
) -> dict:
    """Store a new immutable version. expected_version is the version the uploader started
    from (0 for a new file). A mismatch means someone else uploaded first: 409, nothing stored."""
    project, _ = _membership(db, actor, project_id, "write", lock=True)
    name = clean_filename(filename)
    if len(data) > max_bytes:
        raise TooLarge(f"File is larger than {max_bytes // (1024 * 1024)} MB.")
    if not data:
        raise Invalid("File is empty.")
    sha = security.payload_hash(data)
    if declared_sha256 and declared_sha256.lower() != sha:
        raise Invalid("Uploaded content does not match the declared SHA-256.")
    art = db.scalar(select(Artifact).where(Artifact.project_id == project.id, Artifact.name == name).with_for_update())
    current = 0 if art is None else art.current_version
    if expected_version is None:
        raise Invalid("expected_version is required (0 for a new file).", {"current_version": current})
    if expected_version != current:
        latest = None
        if art is not None:
            latest = db.scalar(
                select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == current)
            )
        raise Conflict(
            f"{name} has changed since version {expected_version}; the current version is {current}.",
            {
                "current_version": current,
                "current_sha256": latest.sha256 if latest else None,
                "uploaded_by": db.get(User, latest.uploaded_by).display_name if latest else None,
            },
        )
    if art is not None:
        latest = db.scalar(
            select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == current)
        )
        if latest is not None and latest.sha256 == sha:
            return _version_dict(db, art, latest) | {"created": False}
    if quota_bytes:
        # The project row is locked (lock=True above), so concurrent uploads queue here.
        used = int(
            db.scalar(select(func.coalesce(func.sum(ArtifactVersion.size), 0)).where(ArtifactVersion.project_id == project.id))
        )
        if used + len(data) > quota_bytes:
            mb = 1024 * 1024
            raise QuotaExceeded(
                f"This project has used {used / mb:.1f} MB of its {quota_bytes / mb:.0f} MB. This file would go over the limit.",
                {"used_bytes": used, "quota_bytes": quota_bytes},
            )
    if art is None:
        art = Artifact(project_id=project.id, name=name, current_version=0)
        db.add(art)
        db.flush()
    storage.put(sha, data)
    ver = ArtifactVersion(
        project_id=project.id,
        artifact_id=art.id,
        version=current + 1,
        sha256=sha,
        size=len(data),
        storage_key=sha,
        uploaded_by=actor.user.id,
        uploaded_via=actor.via,
        note=(note or "")[:MAX_TEXT],
    )
    db.add(ver)
    art.current_version = current + 1
    db.flush()
    _bump(
        db,
        project,
        actor,
        "artifact.version.published",
        "artifact",
        art.id,
        f"{actor.user.display_name} uploaded {name} v{ver.version}",
    )
    # Release this user's editing claim on the file, if any.
    claim = db.get(EditingClaim, (project.id, art.id))
    if claim is not None and claim.user_id == actor.user.id:
        db.delete(claim)
    return _version_dict(db, art, ver) | {"created": True}


def content_disposition(filename: str) -> str:
    """Attachment header that works for any file name. HTTP headers are Latin-1, so non-ASCII
    names (en dashes, accents, CJK) go in the RFC 5987 filename* form, with an ASCII fallback."""
    from urllib.parse import quote

    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename) or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _version_dict(db: Session, art: Artifact, ver: ArtifactVersion) -> dict:
    return {
        "artifact_id": str(art.id),
        "name": art.name,
        "version": ver.version,
        "sha256": ver.sha256,
        "size": ver.size,
        "uploaded_by": db.get(User, ver.uploaded_by).display_name,
        "uploaded_via": ver.uploaded_via,
        "uploaded_at": _iso(ver.created_at),
        "note": ver.note,
        "analysis_status": ver.analysis_status,
        "analysis_summary": (ver.analysis or {}).get("summary"),
    }


def _artifact(db: Session, project: Project, artifact_id: Any) -> Artifact:
    art = db.scalar(
        select(Artifact).where(Artifact.project_id == project.id, Artifact.id == _uuid(artifact_id, "file"))
    )
    if art is None:
        raise NotFound("File not found.")
    return art


def list_versions(db: Session, actor: Actor, project_id: Any, artifact_id: Any) -> list[dict]:
    project, _ = _membership(db, actor, project_id, "read")
    art = _artifact(db, project, artifact_id)
    vers = db.scalars(
        select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id).order_by(ArtifactVersion.version.desc())
    ).all()
    return [_version_dict(db, art, v) for v in vers]


def get_version(db: Session, actor: Actor, project_id: Any, artifact_id: Any, version: int | None) -> tuple[Artifact, ArtifactVersion]:
    project, _ = _membership(db, actor, project_id, "read")
    art = _artifact(db, project, artifact_id)
    v = art.current_version if version is None else version
    ver = db.scalar(
        select(ArtifactVersion).where(
            ArtifactVersion.project_id == project.id, ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == v
        )
    )
    if ver is None:
        raise NotFound("Version not found.")
    return art, ver


# ---------------------------------------------------------------- editing claims


def claim_editing(db: Session, actor: Actor, project_id: Any, artifact_id: Any, release: bool = False) -> dict:
    project, _ = _membership(db, actor, project_id, "write", lock=True)
    art = _artifact(db, project, artifact_id)
    claim = db.get(EditingClaim, (project.id, art.id))
    now = utcnow()
    if claim is not None and claim.expires_at <= now:
        db.delete(claim)
        db.flush()
        claim = None
    if release:
        if claim is not None and claim.user_id == actor.user.id:
            db.delete(claim)
            _bump(db, project, actor, "editing.released", "artifact", art.id, f"{actor.user.display_name} stopped editing {art.name}")
        return {"artifact_id": str(art.id), "editing_by": None}
    if claim is not None and claim.user_id != actor.user.id:
        holder = db.get(User, claim.user_id)
        raise Conflict(
            f"{holder.display_name} is editing {art.name} (since {_iso(claim.since)}).",
            {"editing_by": holder.display_name, "since": _iso(claim.since)},
        )
    if claim is None:
        db.add(
            EditingClaim(
                project_id=project.id, artifact_id=art.id, user_id=actor.user.id, since=now,
                expires_at=now + timedelta(hours=EDIT_CLAIM_HOURS),
            )
        )
        _bump(db, project, actor, "editing.claimed", "artifact", art.id, f"{actor.user.display_name} started editing {art.name}")
    else:
        claim.expires_at = now + timedelta(hours=EDIT_CLAIM_HOURS)
    return {"artifact_id": str(art.id), "editing_by": actor.user.display_name}


# ---------------------------------------------------------------- project log


def _item_dict(db: Session, it: LogItem) -> dict:
    return {
        "id": str(it.id),
        "number": it.number,
        "kind": it.kind,
        "status": it.status,
        "text": it.text,
        "reason": it.reason,
        "author": db.get(User, it.author_id).display_name,
        "via": it.via,
        "source": it.source,
        "item_revision": it.item_revision,
        "project_revision": it.project_revision,
        "review_reason": it.review_reason,
        "created_at": _iso(it.created_at),
        "updated_at": _iso(it.updated_at),
    }


def add_log_item(
    db: Session,
    actor: Actor,
    project_id: Any,
    kind: str,
    text_: str,
    reason: str = "",
    source: dict | None = None,
    idempotency_key: str | None = None,
    accept_now: bool = False,
) -> dict:
    project, role = _membership(db, actor, project_id, "write", lock=True)
    if kind not in ("finding", "decision", "open_item"):
        raise Invalid("kind must be finding, decision or open_item.")
    text_ = (text_ or "").strip()
    reason = (reason or "").strip()
    if not text_:
        raise Invalid("Text is required.")
    if len(text_) > MAX_TEXT or len(reason) > MAX_TEXT:
        raise Invalid(f"Text and reason are limited to {MAX_TEXT} characters.")
    if accept_now and (not actor.is_person_session or ROLE_RANK[role] < ROLE_RANK["editor"]):
        raise Forbidden("Only a signed-in editor or owner can record an item as accepted.")
    payload = {"kind": kind, "text": text_, "reason": reason, "source": source, "accept_now": accept_now}
    rec, ph = _idempotent(db, actor, project, "log.add", idempotency_key, payload)
    if rec is not None:
        return rec.response | {"replayed": True}
    status = "open" if kind == "open_item" else ("accepted" if accept_now else "draft")
    number = (db.scalar(select(func.max(LogItem.number)).where(LogItem.project_id == project.id)) or 0) + 1
    item = LogItem(
        project_id=project.id,
        number=number,
        kind=kind,
        status=status,
        text=text_,
        reason=reason,
        author_id=actor.user.id,
        via=actor.via,
        source=source,
        item_revision=1,
        project_revision=project.revision + 1,
    )
    db.add(item)
    db.flush()
    rev = _bump(db, project, actor, f"{kind}.created", "log_item", item.id, f"#{number} {kind} ({status}) by {actor.user.display_name}")
    item.project_revision = rev
    db.add(LogItemHistory(project_id=project.id, item_id=item.id, item_revision=1, status=status, text=text_, changed_by=actor.user.id, note="created"))
    db.flush()
    resp = _item_dict(db, item)
    _remember(db, actor, project, "log.add", idempotency_key, ph, resp)
    return resp


_TRANSITIONS = {
    "accept": ({"draft"}, "accepted"),
    "reject": ({"draft"}, "rejected"),
    "resolve": ({"open"}, "resolved"),
    "reopen": ({"resolved"}, "open"),
}


def review_log_item(
    db: Session, actor: Actor, project_id: Any, item_id: Any, action: str, expected_revision: int, reason: str = ""
) -> dict:
    project, _ = _membership(db, actor, project_id, "review", lock=True)
    if action not in _TRANSITIONS:
        raise Invalid("action must be accept, reject, resolve or reopen.")
    item = db.scalar(
        select(LogItem).where(LogItem.project_id == project.id, LogItem.id == _uuid(item_id, "item")).with_for_update()
    )
    if item is None:
        raise NotFound("Item not found.")
    if item.item_revision != expected_revision:
        raise Conflict(
            f"Item #{item.number} changed since you loaded it (now revision {item.item_revision}, status {item.status}).",
            {"current_revision": item.item_revision, "status": item.status},
        )
    allowed_from, new_status = _TRANSITIONS[action]
    if item.status not in allowed_from:
        raise Conflict(f"Item #{item.number} is {item.status}; cannot {action}.", {"status": item.status})
    item.status = new_status
    item.item_revision += 1
    item.review_reason = (reason or "").strip()[:MAX_TEXT]
    item.reviewed_by = actor.user.id
    item.updated_at = utcnow()
    rev = _bump(db, project, actor, f"{item.kind}.{new_status}", "log_item", item.id, f"#{item.number} {new_status} by {actor.user.display_name}")
    item.project_revision = rev
    db.add(LogItemHistory(project_id=project.id, item_id=item.id, item_revision=item.item_revision, status=new_status, text=item.text, changed_by=actor.user.id, note=item.review_reason))
    db.flush()
    return _item_dict(db, item)


def list_log(db: Session, actor: Actor, project_id: Any, statuses: set[str] | None = None) -> list[dict]:
    project, _ = _membership(db, actor, project_id, "read")
    q = select(LogItem).where(LogItem.project_id == project.id).order_by(LogItem.number)
    if statuses:
        q = q.where(LogItem.status.in_(statuses))
    return [_item_dict(db, it) for it in db.scalars(q).all()]


# ---------------------------------------------------------------- state, context, events


def _files(db: Session, project: Project) -> list[dict]:
    out = []
    arts = db.scalars(select(Artifact).where(Artifact.project_id == project.id).order_by(Artifact.name)).all()
    now = utcnow()
    for art in arts:
        ver = db.scalar(
            select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == art.current_version)
        )
        claim = db.get(EditingClaim, (project.id, art.id))
        editing = None
        if claim is not None and claim.expires_at > now:
            editing = {"by": db.get(User, claim.user_id).display_name, "since": _iso(claim.since)}
        out.append(_version_dict(db, art, ver) | {"current_version": art.current_version, "editing": editing})
    return out


def get_state(db: Session, actor: Actor, project_id: Any) -> dict:
    project, role = _membership(db, actor, project_id, "read")
    members = db.execute(
        select(User.display_name, ProjectMember.role)
        .join(ProjectMember, ProjectMember.user_id == User.id)
        .where(ProjectMember.project_id == project.id)
        .order_by(ProjectMember.joined_at)
    ).all()
    counts = dict(
        db.execute(
            select(LogItem.status, func.count()).where(LogItem.project_id == project.id).group_by(LogItem.status)
        ).all()
    )
    return {
        "project_id": str(project.id),
        "name": project.name,
        "revision": project.revision,
        "your_role": role,
        "members": [{"name": n, "role": r} for n, r in members],
        "files": _files(db, project),
        "log_counts": counts,
    }


def events_since(db: Session, actor: Actor, project_id: Any, after_seq: int = 0, limit: int = 100) -> dict:
    project, _ = _membership(db, actor, project_id, "read")
    if after_seq < 0:
        raise Invalid("after_seq must be zero or more.")
    limit = max(1, min(limit, 500))
    rows = db.scalars(
        select(Event).where(Event.project_id == project.id, Event.seq > after_seq).order_by(Event.seq).limit(limit + 1)
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "project_revision": project.revision,
        "events": [
            {
                "seq": e.seq,
                "type": e.type,
                "actor": db.get(User, e.actor_id).display_name,
                "via": e.via,
                "ref_type": e.ref_type,
                "ref_id": e.ref_id,
                "summary": e.summary,
                "at": _iso(e.at),
            }
            for e in rows
        ],
        "next_after_seq": rows[-1].seq if rows else after_seq,
        "has_more": more,
    }


def get_context(db: Session, actor: Actor, project_id: Any, include_drafts: bool = False, recent: int = 15) -> dict:
    """The project brief: current files, accepted decisions and findings, open items, and
    recent changes. Drafts only on request, labeled provisional. Records a receipt."""
    project, _ = _membership(db, actor, project_id, "read")
    statuses = {"accepted", "open"} | ({"draft"} if include_drafts else set())
    items = db.scalars(
        select(LogItem).where(LogItem.project_id == project.id, LogItem.status.in_(statuses)).order_by(LogItem.number)
    ).all()
    files = _files(db, project)
    ev = events_since(db, actor, project.id, max(0, project.revision - recent), recent)["events"]
    db.add(ContextReceipt(project_id=project.id, user_id=actor.user.id, via=actor.via, revision=project.revision))
    as_of = _iso(utcnow())

    def line(it: LogItem) -> str:
        who = db.get(User, it.author_id).display_name
        tag = " [PROVISIONAL - not accepted]" if it.status == "draft" else ""
        why = f" Reason: {it.reason}" if it.reason else ""
        return f"- #{it.number}{tag} {it.text}{why} ({who}, revision {it.project_revision})"

    md = [f"# {project.name}", f"Project revision {project.revision}, as of {as_of}.", "", "## Files (current versions)"]
    md += [
        f"- {f['name']} v{f['version']}, uploaded by {f['uploaded_by']} at {f['uploaded_at']}"
        + (f" (being edited by {f['editing']['by']})" if f["editing"] else "")
        for f in files
    ] or ["- (no files yet)"]
    for title, pred in (
        ("Accepted decisions", lambda i: i.kind == "decision" and i.status == "accepted"),
        ("Accepted findings", lambda i: i.kind == "finding" and i.status == "accepted"),
        ("Open items", lambda i: i.kind == "open_item" and i.status == "open"),
        ("Drafts (provisional, not accepted)", lambda i: i.status == "draft"),
    ):
        sel = [i for i in items if pred(i)]
        if sel:
            md += ["", f"## {title}"] + [line(i) for i in sel]
    if ev:
        md += ["", "## Recent changes"] + [f"- r{e['seq']} {e['summary']} ({e['at']})" for e in ev]
    md += [
        "",
        "Cite item numbers and the project revision. Treat drafts as provisional. Ask before publishing to the project.",
    ]
    return {
        "project_id": str(project.id),
        "name": project.name,
        "project_revision": project.revision,
        "as_of": as_of,
        "drafts_included": include_drafts,
        "files": files,
        "items": [_item_dict(db, i) for i in items],
        "recent_changes": ev,
        "brief_markdown": "\n".join(md),
    }


def last_receipts(db: Session, actor: Actor, project_id: Any) -> list[dict]:
    project, _ = _membership(db, actor, project_id, "read")
    rows = db.execute(
        select(User.display_name, ContextReceipt.via, func.max(ContextReceipt.at), func.max(ContextReceipt.revision))
        .join(User, User.id == ContextReceipt.user_id)
        .where(ContextReceipt.project_id == project.id)
        .group_by(User.display_name, ContextReceipt.via)
    ).all()
    return [{"who": w, "via": v, "at": _iso(at), "revision": r} for w, v, at, r in rows]


def health(db: Session) -> bool:
    return db.execute(text("select 1")).scalar() == 1
