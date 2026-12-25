"""Domain logic. Every entry point takes an Actor and checks access here, in one place.
The HTTP API, web pages and MCP connector all call these functions (ADR 0018)."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select, text, tuple_, update
from sqlalchemy.orm import Session

from relay_artifacts.safety import has_invisible

from . import security
from .errors import PROJECT_NOT_FOUND, Conflict, Forbidden, Invalid, NotFound, QuotaExceeded, TooLarge, TooMany, Unauthorized
from .guard import one_line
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
    OAuthRefreshToken,
    Project,
    ProjectMember,
    User,
    Workspace,
    WorkspaceInvite,
    WorkspaceMember,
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


def _utc_clock(dt: datetime) -> str:
    """The database hands times back in the server's own time zone, so convert before saying UTC."""
    return f"{dt.astimezone(timezone.utc):%H:%M} UTC"


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z") if dt else None


# ---------------------------------------------------------------- accounts


def check_signup_allowed(db: Session, invite: str | None) -> None:
    """With RELAY_SIGNUP=invite, only someone holding a live invite may create an account. The
    very first account is exempt, or nobody could start."""
    if db.scalar(select(User.id).limit(1)) is None:
        return
    for preview in (invite_preview, workspace_invite_preview):
        try:
            preview(db, invite or "")
            return
        except NotFound:
            pass
    raise Forbidden("New accounts here need an invite. Open the invite link a teammate sent you, then sign up from there.")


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
    ws = Workspace(name=f"{display_name[:180]}'s workspace", personal=True)
    db.add(ws)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
    db.flush()
    return user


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


WS_RANK = {"member": 1, "admin": 2, "owner": 3}


def effective_role(db: Session, project_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
    """The user's role on a project: their project role, raised to owner if they are an
    owner or admin of the project's workspace. None means no access."""
    role = db.scalar(
        select(ProjectMember.role).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user_id)
    )
    ws_role = db.scalar(
        select(WorkspaceMember.role)
        .join(Project, Project.workspace_id == WorkspaceMember.workspace_id)
        .where(Project.id == project_id, WorkspaceMember.user_id == user_id)
    )
    if ws_role in ("owner", "admin"):
        return "owner"
    return role


ARCHIVED = "This project is archived, so nothing in it can change. An owner can bring it back under People and setup."
CONTENT_LOCK = 7_265_114  # held (shared) while stored contents are written or backed up; see lifecycle.purge


def live(db: Session, project: Project) -> list[Artifact]:
    """The project's files, without archived and deleted ones."""
    return list(db.scalars(
        select(Artifact).where(Artifact.project_id == project.id, Artifact.archived_at.is_(None), Artifact.deleted_at.is_(None)).order_by(Artifact.name)
    ).all())


def _membership(db: Session, actor: Actor, project_id: Any, need: str, lock: bool = False, deleted_ok: bool = False) -> tuple[Project, str]:
    """need: read | write | review | owner. Unknown project, non-member, or a token scoped to
    another project all produce the same NotFound, so existence is never revealed."""
    pid = _uuid(project_id, "project")
    if actor.token.kind == "access" and actor.token.project_id != pid:
        raise NotFound(PROJECT_NOT_FOUND)
    if lock:
        # Take the locks first, then read the role. Otherwise a write could read a role that a
        # concurrent removal or demotion is about to take away, wait for the lock, and then go
        # through after access ended (S7). Lock order is always workspace, then project, the
        # same as workspace removal, so the two can't deadlock. A project never changes
        # workspace, so reading workspace_id before locking is safe.
        wid = db.scalar(select(Project.workspace_id).where(Project.id == pid))
        if wid is None:
            raise NotFound(PROJECT_NOT_FOUND)
        db.execute(select(Workspace.id).where(Workspace.id == wid).with_for_update(read=True))
        project = db.scalar(select(Project).where(Project.id == pid).with_for_update())
        if project is None:
            raise NotFound(PROJECT_NOT_FOUND)
        role = effective_role(db, pid, actor.user.id)
        if role is None:
            raise NotFound(PROJECT_NOT_FOUND)
    else:
        role = effective_role(db, pid, actor.user.id)
        if role is None:
            raise NotFound(PROJECT_NOT_FOUND)
        project = db.scalar(select(Project).where(Project.id == pid))
        if project is None:
            raise NotFound(PROJECT_NOT_FOUND)
    if project.deleted_at is not None and not deleted_ok:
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
    if project.archived_at is not None and need in ("write", "review"):
        raise Forbidden(ARCHIVED)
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


def create_project(db: Session, actor: Actor, name: str, max_projects: int = 0, workspace_id: Any = None) -> Project:
    """Creates a project in the given workspace (any member may), or the creator's personal one."""
    if not actor.is_person_session:
        raise Forbidden("Projects can only be created by a signed-in person.")
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise Invalid("Project name must be 1 to 200 characters.")
    if workspace_id:
        ws, _ = _ws_membership(db, actor, workspace_id, "member")
    else:
        ws = _personal_workspace(db, actor.user)
    if max_projects:
        # Lock the user's row so two simultaneous creates can't both slip under the cap.
        db.execute(select(User.id).where(User.id == actor.user.id).with_for_update())
        owned = db.scalar(select(func.count()).select_from(Project).where(Project.owner_id == actor.user.id, Project.deleted_at.is_(None)))
        if owned >= max_projects:
            raise QuotaExceeded(f"You can own at most {max_projects} projects.")
    project = Project(name=name, owner_id=actor.user.id, workspace_id=ws.id, revision=0)
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=actor.user.id, role="owner"))
    db.flush()
    _bump(db, project, actor, "project.created", "project", project.id, f"Project created: {name}")
    return project


def list_projects(db: Session, actor: Actor, deleted: bool = False) -> list[dict]:
    """Projects the actor can open: their project memberships plus every project in a
    workspace they own or administer."""
    uid = actor.user.id
    admin_ws = select(WorkspaceMember.workspace_id).where(
        WorkspaceMember.user_id == uid, WorkspaceMember.role.in_(("owner", "admin"))
    )
    q = (
        select(Project, ProjectMember.role, Workspace.name, Project.workspace_id.in_(admin_ws))
        .join(Workspace, Workspace.id == Project.workspace_id)
        .outerjoin(ProjectMember, (ProjectMember.project_id == Project.id) & (ProjectMember.user_id == uid))
        .where((ProjectMember.user_id.is_not(None)) | Project.workspace_id.in_(admin_ws))
        .where(Project.deleted_at.is_not(None) if deleted else Project.deleted_at.is_(None))
        .order_by(Project.created_at)
    )
    if actor.token.kind == "access":
        q = q.where(Project.id == actor.token.project_id)
    return [
        {
            "project_id": str(p.id),
            "name": p.name,
            "role": "owner" if is_admin else role,
            "revision": p.revision,
            "workspace_id": str(p.workspace_id),
            "workspace": ws_name,
            "archived": p.archived_at is not None,
            **({"deleted_at": _iso(p.deleted_at)} if deleted else {}),
        }
        for p, role, ws_name, is_admin in db.execute(q).all()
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
    if project.deleted_at is not None:
        raise NotFound("This invite link is invalid, used or expired.")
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
    if project.deleted_at is not None:
        raise NotFound("This invite link is invalid, used or expired.")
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


_BAD_NAME = re.compile(r'[\x00-\x1f<>:"/\\|?*]')  # invisible characters are refused too, below


def clean_filename(name: str) -> str:
    name = (name or "").replace("\\", "/").split("/")[-1].strip()
    if not name or name in {".", ".."} or len(name) > 255 or _BAD_NAME.search(name) or has_invisible(name):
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
    # "model.xlsx" and "Model.xlsx" are the same file, as they are on Windows and Mac. The exact
    # name wins, for projects that already hold both.
    art = db.scalar(
        select(Artifact)
        .where(Artifact.project_id == project.id, func.lower(Artifact.name) == func.lower(name), Artifact.deleted_at.is_(None))
        .order_by((Artifact.name == name).desc(), Artifact.created_at)
        .limit(1)
        .with_for_update()
    )
    if art is not None:
        name = art.name
        if art.archived_at is not None:
            raise Conflict(f"Nothing was saved: {name} is archived in this project. Restore it under People and setup, or save under another name.", {"archived": True})
    elif actor.via == "sync" and db.scalar(
        select(Artifact.id).where(Artifact.project_id == project.id, func.lower(Artifact.name) == func.lower(name), Artifact.deleted_at.is_not(None)).limit(1)
    ):
        # The folder helper sees a file nobody told it was deleted. Don't bring it back by itself.
        raise Conflict(f"Nothing was saved: {name} was deleted from this project. An owner can restore it, or add it again on the project page.", {"deleted": True})
    current = 0 if art is None else art.current_version
    if expected_version is None:
        raise Invalid("expected_version is required (0 for a new file).", {"current_version": current})
    if expected_version != current:
        latest = None
        if art is not None:
            latest = db.scalar(
                select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == current)
            )
        if latest is not None:
            who = ai_label(db.get(User, latest.uploaded_by).display_name, latest.uploaded_via)
            why = f' Their reason: "{_clip(latest.note, 200).rstrip(".")}."' if latest.note else ""
            what = f"{who} saved {name} v{current} at {_utc_clock(latest.created_at)}"
            if expected_version > 0:
                what += f", after the v{expected_version} you started from"
            else:
                what = f"{name} is already in this project. {what}"
            msg = (f"Nothing was saved: {what}.{why} "
                   f"Open v{current}, redo your change on it, and save again.")
        else:
            msg = f"Nothing was saved: {name} is new here, so start from version 0."
        raise Conflict(
            msg,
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
    db.execute(text("select pg_advisory_xact_lock_shared(:k)"), {"k": CONTENT_LOCK})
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
        "uploaded_by_id": str(ver.uploaded_by),
        "uploaded_via": ver.uploaded_via,
        "uploaded_at": _iso(ver.created_at),
        "note": ver.note,
        "analysis_status": ver.analysis_status,
        "analysis_summary": (ver.analysis or {}).get("summary"),
        "ai_text": (ver.analysis or {}).get("ai_text") or [],
        "agreed_by": [a["name"] for a in (ver.review or {}).get("agreed") or []],
        "agreed_through_ai": [a["name"] for a in (ver.review or {}).get("agreed") or [] if a.get("via") == "connector"],
        "confirmed_by_saver": bool((ver.review or {}).get("own")),
    }


def _artifact(db: Session, project: Project, artifact_id: Any, archived_ok: bool = False) -> Artifact:
    art = db.scalar(
        select(Artifact).where(Artifact.project_id == project.id, Artifact.id == _uuid(artifact_id, "file"))
    )
    if art is None or art.deleted_at is not None or (art.archived_at is not None and not archived_ok):
        raise NotFound("File not found.")
    return art


def list_versions(db: Session, actor: Actor, project_id: Any, artifact_id: Any) -> list[dict]:
    project, _ = _membership(db, actor, project_id, "read")
    art = _artifact(db, project, artifact_id)
    vers = db.scalars(
        select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id).order_by(ArtifactVersion.version.desc())
    ).all()
    return [_version_dict(db, art, v) for v in vers]


def get_version(db: Session, actor: Actor, project_id: Any, artifact_id: Any, version: int | None, archived_ok: bool = False) -> tuple[Artifact, ArtifactVersion]:
    project, _ = _membership(db, actor, project_id, "read")
    art = _artifact(db, project, artifact_id, archived_ok)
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
            f"{holder.display_name} is editing {art.name} (since {_utc_clock(claim.since)}).",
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
    if kind not in ("finding", "decision", "open_item", "note"):
        raise Invalid("kind must be finding, decision, open_item or note.")
    if kind == "note" and not actor.is_person_session:
        raise Forbidden("Notes are written by people on the project page.")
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
    status = "open" if kind == "open_item" else ("accepted" if accept_now or kind == "note" else "draft")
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
        did = {"accepted": "agreed with", "rejected": "declined", "resolved": "closed", "open": "reopened"}.get(item.status, "changed")
        who = db.get(User, item.reviewed_by).display_name if item.reviewed_by else "Someone"
        raise Conflict(
            f"{who} already {did} #{item.number} while you had it open, so your choice wasn't saved. Reload to see it.",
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
    out = _item_dict(db, item)
    if action == "accept":
        rivals = _pending_replacements(db, project, item)
        if rivals:
            out["message"] = (f"Agreed with #{item.number}. Note: {', '.join(rivals)} says it replaces this and nobody has agreed with it yet; "
                              "discuss it with your teammate so the file and the decision match.")
    return out


def _pending_replacements(db: Session, project: Project, item: LogItem) -> list[str]:
    """Saved versions, not yet agreed with, that say they replace this item."""
    rows = db.execute(
        select(ArtifactVersion, Artifact.name).join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
        .where(ArtifactVersion.project_id == project.id, ArtifactVersion.review.is_not(None), Artifact.archived_at.is_(None), Artifact.deleted_at.is_(None))
    ).all()
    out = []
    for ver, name in rows:
        rv = ver.review or {}
        if str(item.id) in (rv.get("replaces") or []) and not rv.get("agreed"):
            out.append(f"{name} v{ver.version} (saved by {ai_label(db.get(User, ver.uploaded_by).display_name, ver.uploaded_via)})")
    return out


def stale_key(ref: dict) -> str:
    """A stable name for one stale place, used to remember which places people have fixed."""
    return f"{ref.get('document')}|{ref.get('locator')}|{ref.get('matched_text')}"


def tick_stale_place(db: Session, actor: Actor, project_id: Any, item_id: Any, key: str, done: bool) -> dict:
    """Mark one stale place in a change-check item as fixed (or not). When every place is
    fixed, the item resolves itself; unticking one reopens it. A person's AI may tick too (with
    write access): a tick records that a place was fixed or checked, it doesn't accept a change."""
    project, _ = _membership(db, actor, project_id, "review" if actor.is_person_session else "write", lock=True)
    item = db.scalar(
        select(LogItem).where(LogItem.project_id == project.id, LogItem.id == _uuid(item_id, "item")).with_for_update()
    )
    if item is None or item.kind != "open_item" or not (item.source or {}).get("check"):
        raise NotFound("Item not found.")
    m = re.match(r"replaced by #(\d+)$", item.review_reason or "")
    if item.status == "resolved" and m and done:
        newer = db.scalar(select(LogItem).where(LogItem.project_id == project.id, LogItem.number == int(m.group(1))))
        if newer is not None and key in {stale_key(r) for r in stale_places(db, project, newer)}:
            out = tick_stale_place(db, actor, project_id, newer.id, key, done)
            return out | {"message": f"Checklist #{item.number} was replaced by #{newer.number}, which uses the newest numbers. Your tick was recorded there."}
        return _item_dict(db, item) | {"message": f"Checklist #{item.number} was replaced by #{m.group(1)}, which no longer lists this place. Nothing to do."}
    refs = stale_places(db, project, item)
    keys = {stale_key(r) for r in refs}
    if key not in keys:
        raise Invalid("That place is not part of this item.")
    src = dict(item.source or {})
    done_set = set(src.get("done") or [])
    if done == (key in done_set):
        return _item_dict(db, item)
    done_set = (done_set | {key}) if done else (done_set - {key})
    src["done"] = sorted(done_set)
    item.source = src
    item.item_revision += 1
    item.updated_at = utcnow()
    where = next(r for r in refs if stale_key(r) == key)
    word = "fixed" if done else "un-ticked"
    rev = _bump(db, project, actor, "open_item.checked", "log_item", item.id,
                f"{ai_label(actor.user.display_name, actor.via)} {word} {where.get('document')} {where.get('place') or where.get('locator')}")
    new_status = "resolved" if keys <= done_set else "open"
    if new_status != item.status and item.status in ("open", "resolved"):
        item.status = new_status
        rev = _bump(db, project, actor, f"open_item.{new_status}", "log_item", item.id,
                    f"#{item.number} {'all places fixed' if new_status == 'resolved' else 'reopened'}")
    item.project_revision = rev
    db.add(LogItemHistory(project_id=project.id, item_id=item.id, item_revision=item.item_revision, status=item.status, text=item.text, changed_by=actor.user.id, note=f"{word}: {key}"))
    db.flush()
    return _item_dict(db, item)


def auto_tick_places(db: Session, project: Project, actor: Actor, item: LogItem, keys: set[str], why: str) -> int:
    """Relay itself marks places fixed when a newly saved file no longer has the old number
    there, so nobody has to tell Relay what its own files already show. Returns how many."""
    src = dict(item.source or {})
    done = set(src.get("done") or [])
    new = keys - done
    if not new:
        return 0
    src["done"] = sorted(done | new)
    src["auto_done"] = sorted(set(src.get("auto_done") or []) | new)
    item.source = src
    item.item_revision += 1
    item.updated_at = utcnow()
    sys_actor = Actor(user=actor.user, via="system", token=actor.token)
    n = len(new)
    rev = _bump(db, project, sys_actor, "open_item.checked", "log_item", item.id, f"{why}: {n} {'place' if n == 1 else 'places'} on #{item.number} now fixed")
    all_keys = {stale_key(r) for r in stale_places(db, project, item)}
    if all_keys <= set(src["done"]) and item.status == "open":
        item.status = "resolved"
        rev = _bump(db, project, sys_actor, "open_item.resolved", "log_item", item.id, f"#{item.number} all places fixed")
    item.project_revision = rev
    db.add(LogItemHistory(project_id=project.id, item_id=item.id, item_revision=item.item_revision, status=item.status, text=item.text,
                          changed_by=actor.user.id, note=f"{why}: fixed {', '.join(sorted(new))}"[:MAX_TEXT]))
    db.flush()
    return n


def _open_places(db: Session, project: Project, item: LogItem) -> dict:
    """For an out-of-date checklist: the places not yet ticked, with the key an AI passes to
    mark_places_checked."""
    if item.kind != "open_item" or not (item.source or {}).get("check"):
        return {}
    done = set((item.source or {}).get("done") or [])
    return {"open_places": [
        {"key": p["key"], "document": p.get("document"), "place": p.get("place"), "says": p.get("matched_text"),
         "should_be": p.get("suggested"), "needs_a_person": p.get("confidence") != "definite"}
        for p in stale_places(db, project, item) if p["key"] not in done
    ]}


def check_item_line(db: Session, project: Project, item: LogItem) -> str:
    """An out-of-date checklist as it stands now: only the places nobody has fixed yet."""
    from .analysis import _short

    m = re.match(r"(?:Old|Possible old) numbers from (.+?)(?: still appear|\.(?=\s|$)|:|$)", item.text or "")
    source = m.group(1) if m else "a spreadsheet"
    done = set((item.source or {}).get("done") or [])
    left = [p for p in stale_places(db, project, item) if p["key"] not in done]
    definite = [f"{p['document']} {_short(p.get('locator', ''))} still says {p['matched_text']} (now {p['suggested']})" for p in left if p.get("confidence") == "definite"]
    review = [f"{p['document']} {_short(p.get('locator', ''))} {p['matched_text']}" for p in left if p.get("confidence") != "definite"]
    text = f"Old numbers from {source} still appear: " + "; ".join(definite) if definite else f"Possible old numbers from {source}"
    if review:
        text += ". Needs a person to check: " + "; ".join(review)
    fixed = len(done)
    return text + "." + (f" ({fixed} already fixed.)" if fixed else "")


class CheckSources:
    """What `stale_places` needs for many items, asked once instead of twice per item."""

    def __init__(self, db: Session, project: Project, items: list[LogItem]):
        pairs = [k for k in map(self.key, items) if k is not None]
        self.versions = versions_by_number(db, project, pairs)
        self.names = {a.name for a in live(db, project)}

    @staticmethod
    def key(item: LogItem) -> tuple[uuid.UUID, int] | None:
        src = item.source or {}
        try:
            return uuid.UUID(str(src.get("artifact_id"))), int(src.get("version"))
        except (TypeError, ValueError):
            return None


def versions_by_number(db: Session, project: Project, pairs: list[tuple[uuid.UUID, int]]) -> dict[tuple[uuid.UUID, int], ArtifactVersion]:
    if not pairs:
        return {}
    rows = db.scalars(select(ArtifactVersion).where(
        ArtifactVersion.project_id == project.id, tuple_(ArtifactVersion.artifact_id, ArtifactVersion.version).in_(set(pairs))))
    return {(v.artifact_id, v.version): v for v in rows}


def stale_places(db: Session, project: Project, item: LogItem, sources: CheckSources | None = None) -> list[dict]:
    """The stale places behind a change-check item, read from the stored analysis."""
    src = item.source or {}
    sources = sources or CheckSources(db, project, [item])
    ver = sources.versions.get(CheckSources.key(item))
    if ver is None:
        return []
    from .analysis import _short  # local import: analysis imports this module

    here = sources.names  # places in archived or deleted documents don't count
    refs = [r for r in (ver.analysis or {}).get("stale_references") or [] if r.get("document") in here]
    if src.get("for_document"):
        refs = [r for r in refs if r.get("document") == src["for_document"]]
    if src.get("keys") is not None:  # this item lists only these places (others were already on an open list)
        keep = set(src["keys"])
        refs = [r for r in refs if stale_key(r) in keep]
    seen, out = set(), []
    for r in refs:
        k = stale_key(r)
        if k in seen:
            continue
        seen.add(k)
        out.append(r | {"key": k, "place": _short(r.get("locator", ""))})
    return out


# ---------------------------------------------------------------- agree or discuss on saves


def ai_label(name: str, via: str) -> str:
    return f"{name}'s AI" if via == "connector" else name


def replaceable_items(db: Session, project: Project, numbers: list[int] | None) -> list[LogItem]:
    """The log items a save says it replaces, by number. Checked before anything is saved."""
    out = []
    for n in dict.fromkeys(numbers or []):
        it = db.scalar(select(LogItem).where(LogItem.project_id == project.id, LogItem.number == int(n)))
        if it is None or it.kind == "note":
            raise Invalid(f"#{n} is not a decision, finding or question in this project.")
        out.append(it)
    return out


def mark_replaces(db: Session, ver: ArtifactVersion, items: list[LogItem]) -> None:
    if items:
        ver.review = dict(ver.review or {}) | {"replaces": [str(i.id) for i in items]}


def agree_version(db: Session, actor: Actor, project_id: Any, artifact_id: Any, version: int) -> dict:
    """A person agrees with a saved version (usually a teammate's AI save). Agreeing also
    declines the drafts the save said it replaces, since a person has now chosen the new one.

    D5 (2026-12-11): a person's AI may agree for them once they say so in the chat. It needs
    a write connection, and is recorded and shown as "through their AI"."""
    by_ai = not actor.is_person_session
    project, _ = _membership(db, actor, project_id, "write" if by_ai else "review", lock=True)
    how = " through their AI" if by_ai else ""
    art = _artifact(db, project, artifact_id)
    ver = db.scalar(
        select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == int(version)).with_for_update()
    )
    if ver is None:
        raise NotFound("Version not found.")
    rv = dict(ver.review or {})
    if ver.uploaded_by == actor.user.id:
        # D4 (2026-12-11): you may confirm your own AI's save. It is shown as your own
        # confirmation and still waits for a teammate; it doesn't set aside anyone's drafts.
        if ver.uploaded_via != "connector":
            raise Forbidden("You saved this version yourself; your teammates agree with it or discuss it.")
        if not rv.get("own"):
            ver.review = rv | {"own": {"name": actor.user.display_name, "at": _iso(utcnow()), **({"via": "connector"} if by_ai else {})}}
            _bump(db, project, actor, "artifact.version.confirmed", "artifact", art.id,
                  f"{actor.user.display_name} confirmed their AI's save of {art.name} v{ver.version}{how}")
            db.flush()
        return {"artifact_id": str(art.id), "version": ver.version, "agreed": [a["name"] for a in rv.get("agreed") or []],
                "message": f"Confirmed {art.name} v{ver.version}. Teammates still see it as waiting until one of them agrees."}
    agreed = list(rv.get("agreed") or [])
    if any(a.get("user_id") == str(actor.user.id) for a in agreed):
        return {"artifact_id": str(art.id), "version": ver.version, "agreed": [a["name"] for a in agreed]}
    agreed.append({"user_id": str(actor.user.id), "name": actor.user.display_name, "at": _iso(utcnow()), **({"via": "connector"} if by_ai else {})})
    ver.review = rv | {"agreed": agreed}
    _bump(db, project, actor, "artifact.version.agreed", "artifact", art.id, f"{actor.user.display_name} agreed with {art.name} v{ver.version}{how}")
    for item_id in rv.get("replaces") or []:
        it = db.scalar(select(LogItem).where(LogItem.project_id == project.id, LogItem.id == _uuid(item_id)).with_for_update())
        if it is None or it.status != "draft":
            continue
        it.status = "rejected"
        it.item_revision += 1
        it.review_reason = f"Replaced by {art.name} v{ver.version}" + (f" ({actor.user.display_name} agreed{how})" if by_ai else "")
        it.reviewed_by = actor.user.id
        it.updated_at = utcnow()
        it.project_revision = _bump(
            db, project, actor, f"{it.kind}.rejected", "log_item", it.id, f"#{it.number} set aside: replaced by {art.name} v{ver.version}"
        )
        db.add(LogItemHistory(project_id=project.id, item_id=it.id, item_revision=it.item_revision, status="rejected", text=it.text, changed_by=actor.user.id, note=it.review_reason))
    db.flush()
    out = {"artifact_id": str(art.id), "version": ver.version, "agreed": [a["name"] for a in agreed]}
    if by_ai:
        out["message"] = f"Agreed with {art.name} v{ver.version} for {actor.user.display_name}. Teammates see it as agreed through your AI."
    if ver.version < art.current_version:
        cur = db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == art.current_version))
        who = ai_label(db.get(User, cur.uploaded_by).display_name, cur.uploaded_via)
        out["message"] = f"Agreed with {art.name} v{ver.version}. Note: {who} has since saved v{cur.version}, which needs its own look."
    return out


def version_about(db: Session, project: Project, artifact_id: Any, version: Any) -> dict:
    """The source stored on a note that discusses a version."""
    art = _artifact(db, project, artifact_id)
    ver = db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == int(version)))
    if ver is None:
        raise NotFound("Version not found.")
    return {"about": {"artifact_id": str(art.id), "version": ver.version, "name": art.name}}


def list_log(db: Session, actor: Actor, project_id: Any, statuses: set[str] | None = None) -> list[dict]:
    project, _ = _membership(db, actor, project_id, "read")
    q = select(LogItem).where(LogItem.project_id == project.id).order_by(LogItem.number)
    if statuses:
        q = q.where(LogItem.status.in_(statuses))
    return [_item_dict(db, it) for it in db.scalars(q).all()]


# ---------------------------------------------------------------- state, context, events


def _files(db: Session, project: Project) -> list[dict]:
    """Every live file with its newest version. Asks the database a fixed number of questions,
    however many files there are: this runs several times for each page."""
    out = []
    arts = live(db, project)
    now = utcnow()
    versions = {v.artifact_id: v for v in db.scalars(
        select(ArtifactVersion).join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
        .where(Artifact.project_id == project.id, ArtifactVersion.version == Artifact.current_version)
    )}
    claims = {c.artifact_id: c for c in db.scalars(select(EditingClaim).where(EditingClaim.project_id == project.id))}
    # Held in a variable so the db.get(User) calls below find them without asking again.
    people = db.scalars(select(User).where(User.id.in_(  # noqa: F841
        {v.uploaded_by for v in versions.values()} | {c.user_id for c in claims.values()}))).all()
    for art in arts:
        ver = versions[art.id]
        claim = claims.get(art.id)
        editing = None
        if claim is not None and claim.expires_at > now:
            editing = {"by": db.get(User, claim.user_id).display_name, "since": _iso(claim.since)}
        out.append(_version_dict(db, art, ver) | {"current_version": art.current_version, "editing": editing,
                                                   "replaces": list((ver.review or {}).get("replaces") or [])})
    return out


def get_state(db: Session, actor: Actor, project_id: Any) -> dict:
    project, role = _membership(db, actor, project_id, "read")
    members = db.execute(
        select(User.id, User.display_name, ProjectMember.role)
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
        "archived": project.archived_at is not None,
        "workspace_id": str(project.workspace_id),
        "members": [{"user_id": str(u), "name": n, "role": r} for u, n, r in members],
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
    last_seen = db.scalar(
        select(func.max(ContextReceipt.revision)).where(ContextReceipt.project_id == project.id, ContextReceipt.user_id == actor.user.id)
    )
    since = last_seen if last_seen is not None and last_seen < project.revision else None
    # The newest ones. After a long time away there are more than fit, and the brief says so.
    start = max(since or 0, project.revision - recent)
    ev = events_since(db, actor, project.id, start, recent)["events"]
    earlier = start - since if since is not None else 0
    db.add(ContextReceipt(project_id=project.id, user_id=actor.user.id, via=actor.via, revision=project.revision))
    as_of = _iso(utcnow())

    recent_notes = {i.number for i in sorted((i for i in items if i.kind == "note"), key=lambda i: i.number)[-10:]}

    def line(it: LogItem) -> str:
        if it.kind == "open_item" and (it.source or {}).get("check"):
            return f"- #{it.number} {check_item_line(db, project, it)}"
        who = db.get(User, it.author_id).display_name
        tag = " [PROVISIONAL - not accepted]" if it.status == "draft" else ""
        why = f" Reason: {it.reason}" if it.reason else ""
        rep = f" [{replaced_by[str(it.id)]} says it replaces this; not yet agreed]" if str(it.id) in replaced_by else ""
        return f"- #{it.number}{tag} {it.text}{why} ({who}{' via AI connector' if it.via == 'connector' else ''}){rep}"

    md = [f"# {project.name}", f"Project revision {project.revision}, as of {as_of}.", "", "## Files (current versions)"]
    replaced_by = {r: f"{f['name']} v{f['version']}" for f in files if f["uploaded_via"] == "connector" and not f["agreed_by"] for r in f.get("replaces") or []}

    def file_line(f: dict) -> str:
        out = f"- {f['name']} v{f['version']}, saved by {ai_label(f['uploaded_by'], f['uploaded_via'])} at {f['uploaded_at']}"
        if f["version"] > 1 and f["note"]:
            out += f'. Why: "{f["note"]}"'
        if f["uploaded_via"] == "connector" and f["version"] > 1:
            names = [n + (" (through their AI)" if n in f.get("agreed_through_ai", []) else "") for n in f["agreed_by"]]
            out += f". Agreed by {', '.join(names)}" if names else ". No teammate has agreed yet"
            if f.get("confirmed_by_saver"):
                out += f" ({f['uploaded_by']} confirmed it)"
            reps = [db.get(LogItem, _uuid(r)) for r in f.get("replaces") or []]
            nums = [f'#{r.number} ("{_clip(r.text)}")' for r in reps if r is not None]
            if nums:
                out += f". Says it replaces {', '.join(nums)}"
        if f["editing"]:
            out += f" (being edited by {f['editing']['by']})"
        return out

    for f in files:
        md.append(file_line(f))
        md += [f"  - {c}" for c in _change_lines(db, project, f)]
    if not files:
        md.append("- (no files yet)")
    md += _waiting_lines(db, project, actor, files, items)
    for title, pred in (
        ("Accepted decisions", lambda i: i.kind == "decision" and i.status == "accepted"),
        ("Accepted findings", lambda i: i.kind == "finding" and i.status == "accepted"),
        ("Open items", lambda i: i.kind == "open_item" and i.status == "open"),
        ("Recent notes from people", lambda i: i.kind == "note" and i.number in recent_notes),
        ("Drafts (provisional, not accepted)", lambda i: i.status == "draft"),
    ):
        sel = [i for i in items if pred(i)]
        if sel:
            md += ["", f"## {title}"] + [line(i) for i in sel]
            older = sum(1 for i in items if i.kind == "note") - len(sel) if title.startswith("Recent notes") else 0
            if older > 0:
                md.append(f"- {older} older note{'' if older == 1 else 's'} not listed here; search finds {'it' if older == 1 else 'them'}.")
    if ev:
        title = f"## New since you or your AI last looked (revision {since})" if since is not None else "## Recent changes"
        md += ["", title]
        if earlier:
            md.append(f"- {earlier} earlier change{'' if earlier == 1 else 's'} since then {'isn' if earlier == 1 else 'aren'}'t listed here. "
                      f"get_changes_since with revision {since} lists {'it' if earlier == 1 else 'them all'}.")
        md += [f"- r{e['seq']} {e['summary']} ({e['at']})" for e in ev]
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
        "items": [_item_dict(db, i) | _open_places(db, project, i) for i in items],
        "recent_changes": ev,
        "brief_markdown": "\n".join(one_line(m) for m in md),
    }


MAX_BRIEF_CHANGES = 8


def _clip(text: str, n: int = 120) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _change_lines(db: Session, project: Project, f: dict) -> list[str]:
    """What changed in a spreadsheet's current version, cell by cell, so an AI catching up
    knows the actual numbers without another call."""
    if f["version"] < 2 or not f["name"].lower().endswith((".xlsx", ".xlsm")):
        return []
    ver = db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == _uuid(f["artifact_id"]), ArtifactVersion.version == f["version"]))
    a = (ver.analysis or {}) if ver is not None else {}
    changes = [c for c in a.get("changes") or [] if c.get("kind") in ("value_changed", "formula_changed", "added", "removed", "possibly_stale")]
    if not changes:
        return []
    from .workbench import fmt  # local import: workbench imports this module

    out = [f"Changed from v{a.get('compared_to_version', f['version'] - 1)}:"]
    for c in changes[:MAX_BRIEF_CHANGES]:
        label = f" {c['label']}" if c.get("label") else ""
        note = " (formula result not recalculated; don't trust it)" if c.get("kind") == "possibly_stale" or "cache_missing" in (c.get("flags") or []) else ""
        out.append(f"{c['locator']}{label}: {fmt(c.get('old_value'), c.get('shown_as', ''))} to {fmt(c.get('new_value'), c.get('shown_as', ''))}{note}")
    if len(changes) > MAX_BRIEF_CHANGES:
        out.append(f"and {len(changes) - MAX_BRIEF_CHANGES} more (get_file_changes lists all)")
    return [out[0] + " " + "; ".join(out[1:])] if len(out) <= 3 else [out[0]] + out[1:]


def _waiting_lines(db: Session, project: Project, actor: Actor, files: list[dict], items: list[LogItem]) -> list[str]:
    """What waits on the person this brief is for, and one suggested next step."""
    me = str(actor.user.id)
    saves = [f for f in files if f["uploaded_via"] == "connector" and f["version"] > 1 and not f["agreed_by"] and f["uploaded_by_id"] != me]
    drafts = db.scalars(
        select(LogItem).where(LogItem.project_id == project.id, LogItem.status == "draft", LogItem.author_id != actor.user.id).order_by(LogItem.number)
    ).all()
    out_of_date = [i for i in items if i.kind == "open_item" and i.status == "open" and (i.source or {}).get("check")]
    lines = []
    for f in saves:
        lines.append(f"- Waiting on you: agree with or discuss {f['name']} v{f['version']}, saved by {ai_label(f['uploaded_by'], f['uploaded_via'])}.")
    for d in drafts:
        who = ai_label(db.get(User, d.author_id).display_name, d.via)
        lines.append(f'- Waiting on you: draft {d.kind.replace("open_item", "question")} #{d.number} by {who}: "{_clip(d.text)}" (agree or decline).')
    if out_of_date:
        lines.append(f"- Waiting on you: out-of-date places in other files (see {', '.join(f'#{i.number}' for i in out_of_date)} under Open items).")
    user = actor.user.display_name
    if saves:
        f = saves[0]
        step = f"Suggested next step for {user}: read what changed in {f['name']} v{f['version']} and why, then agree with it (saying so here is enough) or discuss it."
    elif out_of_date:
        step = f"Suggested next step for {user}: update the out-of-date places (open_file, edit, save_file with a reason)."
    elif drafts:
        step = f"Suggested next step for {user}: agree with or decline draft #{drafts[0].number}."
    else:
        step = f"Nothing is waiting on {user} right now."
    return ["", f"## Waiting on {user}"] + lines + [step]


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


# ---------------------------------------------------------------- workspaces (S6)

WORKSPACE_NOT_FOUND = "Workspace not found."


def _personal_workspace(db: Session, user: User) -> Workspace:
    ws = db.scalar(
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(Workspace.personal.is_(True), WorkspaceMember.user_id == user.id, WorkspaceMember.role == "owner")
        .order_by(Workspace.created_at)
        .limit(1)
    )
    if ws is None:  # e.g. the owner handed it over; make a new one
        ws = Workspace(name=f"{user.display_name[:180]}'s workspace", personal=True)
        db.add(ws)
        db.flush()
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
        db.flush()
    return ws


def _ws_membership(db: Session, actor: Actor, workspace_id: Any, need: str, lock: bool = False) -> tuple[Workspace, str]:
    """need: member | admin | owner. Workspaces are managed by people, not tokens. Outsiders
    and unknown ids get the same NotFound."""
    if not actor.is_person_session:
        raise Forbidden("Workspaces can only be managed by a signed-in person.")
    try:
        wid = workspace_id if isinstance(workspace_id, uuid.UUID) else uuid.UUID(str(workspace_id))
    except (ValueError, TypeError):
        raise NotFound(WORKSPACE_NOT_FOUND)
    q = select(Workspace).where(Workspace.id == wid)
    if lock:
        q = q.with_for_update()
    ws = db.scalar(q)
    role = None
    if ws is not None:
        role = db.scalar(
            select(WorkspaceMember.role).where(WorkspaceMember.workspace_id == wid, WorkspaceMember.user_id == actor.user.id)
        )
    if ws is None or role is None:
        raise NotFound(WORKSPACE_NOT_FOUND)
    if WS_RANK[role] < WS_RANK[need]:
        raise Forbidden("Only workspace owners can do this." if need == "owner" else "Only workspace owners and admins can do this.")
    return ws, role


def create_workspace(db: Session, actor: Actor, name: str) -> Workspace:
    if not actor.is_person_session:
        raise Forbidden("Workspaces can only be created by a signed-in person.")
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise Invalid("Workspace name must be 1 to 200 characters.")
    ws = Workspace(name=name, personal=False)
    db.add(ws)
    db.flush()
    db.add(WorkspaceMember(workspace_id=ws.id, user_id=actor.user.id, role="owner"))
    db.flush()
    return ws


def list_workspaces(db: Session, actor: Actor) -> list[dict]:
    if not actor.is_person_session:
        raise Forbidden("Workspaces can only be managed by a signed-in person.")
    rows = db.execute(
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == actor.user.id)
        .order_by(Workspace.personal.desc(), Workspace.created_at)
    ).all()
    return [{"workspace_id": str(w.id), "name": w.name, "personal": w.personal, "role": r} for w, r in rows]


def get_workspace(db: Session, actor: Actor, workspace_id: Any) -> dict:
    ws, role = _ws_membership(db, actor, workspace_id, "member")
    members = db.execute(
        select(User.id, User.display_name, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .where(WorkspaceMember.workspace_id == ws.id)
        .order_by(WorkspaceMember.joined_at)
    ).all()
    projects = db.execute(
        select(Project.id, Project.name, ProjectMember.role)
        .outerjoin(ProjectMember, (ProjectMember.project_id == Project.id) & (ProjectMember.user_id == actor.user.id))
        .where(Project.workspace_id == ws.id, Project.deleted_at.is_(None))
        .order_by(Project.created_at)
    ).all()
    admin = role in ("owner", "admin")
    return {
        "workspace_id": str(ws.id),
        "name": ws.name,
        "personal": ws.personal,
        "your_role": role,
        "members": [{"user_id": str(u), "name": n, "role": r} for u, n, r in members],
        # Members see names only; your_role tells them whether they can open it.
        "projects": [
            {"project_id": str(pid), "name": n, "your_role": "owner" if admin else r} for pid, n, r in projects
        ],
    }


def rename_workspace(db: Session, actor: Actor, workspace_id: Any, name: str) -> dict:
    ws, _ = _ws_membership(db, actor, workspace_id, "admin")
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise Invalid("Workspace name must be 1 to 200 characters.")
    ws.name = name
    return {"workspace_id": str(ws.id), "name": ws.name}


def create_workspace_invite(db: Session, actor: Actor, workspace_id: Any, role: str, hours: int) -> tuple[str, WorkspaceInvite]:
    if role not in ("admin", "member"):
        raise Invalid("Role must be admin or member.")
    ws, _ = _ws_membership(db, actor, workspace_id, "owner" if role == "admin" else "admin")
    raw = security.new_token("workspace_invite")
    inv = WorkspaceInvite(
        workspace_id=ws.id, token_hash=security.token_hash(raw), role=role, created_by=actor.user.id,
        expires_at=utcnow() + timedelta(hours=hours),
    )
    db.add(inv)
    db.flush()
    return raw, inv


def _live_ws_invite(db: Session, raw_token: str, lock: bool = False) -> WorkspaceInvite:
    q = select(WorkspaceInvite).where(WorkspaceInvite.token_hash == security.token_hash(raw_token or ""))
    if lock:
        q = q.with_for_update()
    inv = db.scalar(q)
    if inv is None or inv.used_at is not None or inv.expires_at <= utcnow():
        raise NotFound("This invite link is invalid, used or expired.")
    return inv


def workspace_invite_preview(db: Session, raw_token: str) -> dict:
    inv = _live_ws_invite(db, raw_token)
    ws = db.get(Workspace, inv.workspace_id)
    return {"workspace_name": ws.name, "role": inv.role, "invited_by": db.get(User, inv.created_by).display_name}


def accept_workspace_invite(db: Session, actor: Actor, raw_token: str) -> dict:
    if not actor.is_person_session:
        raise Forbidden("Invites can only be accepted by a signed-in person.")
    inv = _live_ws_invite(db, raw_token, lock=True)
    ws = db.scalar(select(Workspace).where(Workspace.id == inv.workspace_id).with_for_update())
    member = db.get(WorkspaceMember, (ws.id, actor.user.id))
    if member is None:
        member = WorkspaceMember(workspace_id=ws.id, user_id=actor.user.id, role=inv.role)
        db.add(member)
    elif WS_RANK[inv.role] > WS_RANK[member.role]:
        member.role = inv.role  # never a downgrade
    inv.used_at, inv.used_by = utcnow(), actor.user.id
    db.flush()
    return {"workspace_id": str(ws.id), "name": ws.name, "role": member.role}


def _owner_count(db: Session, workspace_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count()).select_from(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == "owner"
        )
    )


def _target_ws_member(db: Session, ws: Workspace, user_id: Any) -> WorkspaceMember:
    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        raise NotFound("Member not found.")
    m = db.get(WorkspaceMember, (ws.id, uid))
    if m is None:
        raise NotFound("Member not found.")
    return m


def change_workspace_role(db: Session, actor: Actor, workspace_id: Any, user_id: Any, role: str) -> dict:
    """Owners manage owners and admins. Admins can't change roles at all (they can remove
    members). The last owner can't be demoted."""
    if role not in WS_RANK:
        raise Invalid("Role must be owner, admin or member.")
    ws, _ = _ws_membership(db, actor, workspace_id, "owner", lock=True)
    m = _target_ws_member(db, ws, user_id)
    if m.role == "owner" and role != "owner" and _owner_count(db, ws.id) <= 1:
        raise Conflict("A workspace must keep at least one owner. Make someone else an owner first.")
    old, m.role = m.role, role
    db.flush()
    if WS_RANK[role] < WS_RANK["admin"] <= WS_RANK[old]:
        _revoke_lost_access(db, ws.id, m.user_id)
    return {"user_id": str(m.user_id), "role": m.role}


def _revoke_lost_access(db: Session, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """After someone loses a workspace role, revoke their access tokens and OAuth grants for
    every project in the workspace they can no longer open. Sessions are per person and stay."""
    now = utcnow()
    pids = db.scalars(select(Project.id).where(Project.workspace_id == workspace_id)).all()
    lost = [pid for pid in pids if effective_role(db, pid, user_id) is None]
    if not lost:
        return
    db.execute(
        update(AuthToken)
        .where(AuthToken.user_id == user_id, AuthToken.kind == "access", AuthToken.project_id.in_(lost), AuthToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    db.execute(
        update(OAuthRefreshToken)
        .where(OAuthRefreshToken.user_id == user_id, OAuthRefreshToken.project_id.in_(lost), OAuthRefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    db.execute(
        EditingClaim.__table__.delete().where(EditingClaim.user_id == user_id, EditingClaim.project_id.in_(lost))
    )


def remove_workspace_member(db: Session, actor: Actor, workspace_id: Any, user_id: Any) -> dict:
    """Anyone may leave. Admins may remove members; owners may remove anyone. The last owner
    can't leave or be removed. Removal takes the person off every project in the workspace and
    revokes their tokens and OAuth grants for those projects, in the same transaction."""
    ws, my_role = _ws_membership(db, actor, workspace_id, "member", lock=True)
    m = _target_ws_member(db, ws, user_id)
    is_self = m.user_id == actor.user.id
    if not is_self:
        if my_role == "member":
            raise Forbidden("Only workspace owners and admins can do this.")
        if my_role == "admin" and m.role != "member":
            raise Forbidden("Only workspace owners can remove owners or admins.")
    if m.role == "owner" and _owner_count(db, ws.id) <= 1:
        raise Conflict("A workspace must keep at least one owner. Make someone else an owner first.")
    db.delete(m)
    db.flush()
    pids = db.scalars(select(Project.id).where(Project.workspace_id == ws.id)).all()
    removed = 0
    for pid in pids:
        pm = db.get(ProjectMember, (pid, m.user_id))
        if pm is not None:
            db.delete(pm)
            removed += 1
            project = db.scalar(select(Project).where(Project.id == pid).with_for_update())
            _bump(db, project, actor, "member.removed", "user", m.user_id, "A member was removed with the workspace")
    db.flush()
    _revoke_lost_access(db, ws.id, m.user_id)
    return {"removed_from_projects": removed}


# ---------------------------------------------------------------- project members (S6)


def _target_project_member(db: Session, project: Project, user_id: Any) -> ProjectMember:
    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        raise NotFound("Member not found.")
    m = db.get(ProjectMember, (project.id, uid))
    if m is None:
        raise NotFound("Member not found.")
    return m


def _project_owner_count(db: Session, project_id: uuid.UUID) -> int:
    return db.scalar(
        select(func.count()).select_from(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.role == "owner")
    )


def add_project_member(db: Session, actor: Actor, project_id: Any, user_id: Any, role: str) -> dict:
    """Project owners (including workspace admins) can add people who are already in the
    project's workspace, without an invite link."""
    if role not in ROLE_RANK:
        raise Invalid("Role must be owner, editor or viewer.")
    project, _ = _membership(db, actor, project_id, "owner", lock=True)
    if db.get(WorkspaceMember, (project.workspace_id, actor.user.id)) is None:
        # A guest owner can't use this to probe who is in the workspace (S7); invite links still work.
        raise NotFound("That person isn't in this project's workspace.")
    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        raise NotFound("That person isn't in this project's workspace.")
    if db.get(WorkspaceMember, (project.workspace_id, uid)) is None:
        raise NotFound("That person isn't in this project's workspace.")
    m = db.get(ProjectMember, (project.id, uid))
    if m is None:
        db.add(ProjectMember(project_id=project.id, user_id=uid, role=role))
    else:
        m.role = role
    db.flush()
    _bump(db, project, actor, "member.joined", "user", uid, f"{db.get(User, uid).display_name} added as {role}")
    return {"user_id": str(uid), "role": role}


def change_project_role(db: Session, actor: Actor, project_id: Any, user_id: Any, role: str) -> dict:
    if role not in ROLE_RANK:
        raise Invalid("Role must be owner, editor or viewer.")
    project, _ = _membership(db, actor, project_id, "owner", lock=True)
    m = _target_project_member(db, project, user_id)
    if m.role == "owner" and role != "owner" and _project_owner_count(db, project.id) <= 1:
        raise Conflict("A project must keep at least one owner. Make someone else an owner first.")
    m.role = role
    db.flush()
    _bump(db, project, actor, "member.role_changed", "user", m.user_id, f"{db.get(User, m.user_id).display_name} is now {role}")
    return {"user_id": str(m.user_id), "role": role}


def remove_project_member(db: Session, actor: Actor, project_id: Any, user_id: Any) -> dict:
    """Owners remove anyone; anyone may leave. The last project owner can't be removed.
    The removed person's tokens and OAuth grants for this project are revoked at once, unless
    they still have access as a workspace owner or admin."""
    pid = _uuid(project_id, "project")
    is_self = str(user_id) == str(actor.user.id)
    project, _ = _membership(db, actor, pid, "read" if is_self else "owner", lock=True)
    if is_self and not actor.is_person_session:
        raise Forbidden("This needs a signed-in person.")
    m = _target_project_member(db, project, user_id)
    if m.role == "owner" and _project_owner_count(db, project.id) <= 1:
        raise Conflict("A project must keep at least one owner. Make someone else an owner first.")
    db.delete(m)
    db.flush()
    _bump(db, project, actor, "member.removed", "user", m.user_id, f"{db.get(User, m.user_id).display_name} was removed")
    still = effective_role(db, project.id, m.user_id)
    if still is None:
        now = utcnow()
        db.execute(
            update(AuthToken)
            .where(AuthToken.user_id == m.user_id, AuthToken.kind == "access", AuthToken.project_id == project.id, AuthToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        db.execute(
            update(OAuthRefreshToken)
            .where(OAuthRefreshToken.user_id == m.user_id, OAuthRefreshToken.project_id == project.id, OAuthRefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        db.execute(EditingClaim.__table__.delete().where(EditingClaim.user_id == m.user_id, EditingClaim.project_id == project.id))
    return {"user_id": str(m.user_id), "still_has_access_via_workspace": still is not None}
