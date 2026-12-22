"""Rename, archive and delete, for projects and files (2026-12-22).

- Archive: set aside. An archived project is read-only; an archived file leaves the file list,
  the number checks and what AIs read. Either can be brought back at any time.
- Delete: goes to the trash for TRASH_DAYS, where an owner can restore it. After that the
  cleanup removes it for good (`purge`).
- Only a signed-in person can do any of this, never an AI connection or an access token.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from . import services as svc
from .errors import Conflict, Forbidden, Invalid, NotFound
from .models import Artifact, ArtifactVersion, EditingClaim, LogItem, LogItemHistory, Project, utcnow

log = logging.getLogger("relay.lifecycle")

TRASH_DAYS = 30


def _person(actor: svc.Actor) -> None:
    if not actor.is_person_session:
        raise Forbidden("Only a signed-in person can rename, archive or delete, not an AI connection or token.")


def _same_name(typed: str, name: str) -> bool:
    return " ".join((typed or "").split()).casefold() == " ".join(name.split()).casefold()


def _left(deleted_at: datetime) -> int:
    return max(0, (deleted_at + timedelta(days=TRASH_DAYS) - utcnow()).days)


# ---------------------------------------------------------------- projects


def rename_project(db: Session, actor: svc.Actor, project_id: Any, name: str) -> dict:
    _person(actor)
    project, _ = svc._membership(db, actor, project_id, "owner", lock=True)
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise Invalid("Project name must be 1 to 200 characters.")
    if name != project.name:
        old, project.name = project.name, name
        svc._bump(db, project, actor, "project.renamed", "project", project.id, f"{actor.user.display_name} renamed the project from {svc._clip(old, 100)} to {svc._clip(name, 100)}")
    return {"message": f"Renamed to {name}."}


def archive_project(db: Session, actor: svc.Actor, project_id: Any, archived: bool) -> dict:
    _person(actor)
    project, _ = svc._membership(db, actor, project_id, "owner", lock=True)
    if archived != (project.archived_at is not None):
        project.archived_at = utcnow() if archived else None
        svc._bump(db, project, actor, "project.archived" if archived else "project.unarchived", "project", project.id,
                  f"{actor.user.display_name} {'archived the project' if archived else 'brought the project back from the archive'}")
    return {"message": f"{project.name} is archived. Everyone can still read it, and nobody can change it." if archived else f"{project.name} is active again."}


def delete_project(db: Session, actor: svc.Actor, project_id: Any, typed_name: str) -> dict:
    _person(actor)
    project, _ = svc._membership(db, actor, project_id, "owner", lock=True)
    if not _same_name(typed_name, project.name):
        raise Invalid("Nothing was deleted: the name you typed doesn't match the project's name.")
    project.deleted_at, project.deleted_by = utcnow(), actor.user.id
    svc._bump(db, project, actor, "project.deleted", "project", project.id, f"{actor.user.display_name} moved the project to the trash")
    return {"message": f"{project.name} is in the trash. An owner can restore it for {TRASH_DAYS} days."}


def restore_project(db: Session, actor: svc.Actor, project_id: Any) -> dict:
    _person(actor)
    project, _ = svc._membership(db, actor, project_id, "owner", lock=True, deleted_ok=True)
    if project.deleted_at is not None:
        project.deleted_at = project.deleted_by = None
        svc._bump(db, project, actor, "project.restored", "project", project.id, f"{actor.user.display_name} restored the project from the trash")
    return {"message": f"{project.name} is back."}


# ---------------------------------------------------------------- files


def _any_file(db: Session, project: Project, artifact_id: Any) -> Artifact:
    art = db.scalar(select(Artifact).where(Artifact.project_id == project.id, Artifact.id == svc._uuid(artifact_id, "file")).with_for_update())
    if art is None:
        raise NotFound("File not found.")
    return art


def _name_taken(db: Session, project: Project, name: str, but: Artifact) -> bool:
    return db.scalar(
        select(Artifact.id).where(Artifact.project_id == project.id, Artifact.deleted_at.is_(None), Artifact.id != but.id, func.lower(Artifact.name) == func.lower(name)).limit(1)
    ) is not None


def _move_references(db: Session, project: Project, old: str, new: str) -> None:
    """Checks remember documents by name. Carry the ticks and the open places over to the new
    one, or a rename would look like every old number had been fixed."""
    def key(k: str) -> str:
        return new + k[len(old):] if k.startswith(old + "|") else k

    for ver in db.scalars(select(ArtifactVersion).where(ArtifactVersion.project_id == project.id, ArtifactVersion.analysis.is_not(None))).all():
        refs = ver.analysis.get("stale_references") or []
        if any(r.get("document") == old for r in refs):
            ver.analysis = ver.analysis | {"stale_references": [r | {"document": new} if r.get("document") == old else r for r in refs]}
    for it in db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item")).all():
        src = it.source or {}
        if not src.get("check"):
            continue
        changed = {k: sorted(key(x) for x in src[k]) for k in ("done", "auto_done", "keys") if src.get(k)}
        if src.get("for_document") == old:
            changed["for_document"] = new
        it.source = src | changed
        it.text = re.sub(r"(?<![\w.-])" + re.escape(old) + r"(?![\w-])", lambda _: new, it.text)[:5000]


def rename_file(db: Session, actor: svc.Actor, project_id: Any, artifact_id: Any, name: str) -> dict:
    _person(actor)
    project, _ = svc._membership(db, actor, project_id, "write", lock=True)
    art = _any_file(db, project, artifact_id)
    if art.deleted_at is not None:
        raise NotFound("File not found.")
    name = svc.clean_filename(name)
    ext = Path(art.name).suffix
    if Path(name).suffix.lower() != ext.lower():
        if Path(name).suffix.lower() in KNOWN_EXT:
            raise Invalid(f"A rename can't change the file type. Keep {ext or 'the name without an ending'}.")
        name = svc.clean_filename(name + ext)
    if name == art.name:
        return {"message": f"It's already called {name}."}
    if _name_taken(db, project, name, art):
        raise Conflict(f"There's already a file called {name} in this project.")
    old, art.name = art.name, name
    db.flush()
    _move_references(db, project, old, name)
    svc._bump(db, project, actor, "artifact.renamed", "artifact", art.id, f"{actor.user.display_name} renamed {svc._clip(old, 110)} to {svc._clip(name, 110)}")
    return {"message": f"Renamed to {name}. Anyone using the folder helper gets it under the new name; their old copy stays on their computer."}


KNOWN_EXT = {".xlsx", ".xlsm", ".xls", ".csv", ".pptx", ".ppt", ".docx", ".doc", ".pdf", ".md", ".txt"}


def _close_empty_checks(db: Session, project: Project, actor: svc.Actor, art: Artifact, why: str) -> None:
    """Once a file is set aside, a checklist about it, or one with nothing left on it, is closed."""
    sys_actor = svc.Actor(user=actor.user, via="system", token=actor.token)
    for it in db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item", LogItem.status == "open")).all():
        src = it.source or {}
        if not src.get("check"):
            continue
        model = src.get("model_artifact_id") or src.get("artifact_id")
        left = [p for p in svc.stale_places(db, project, it) if p["key"] not in set(src.get("done") or [])]
        if model != str(art.id) and left:
            continue
        it.status = "resolved"
        it.item_revision += 1
        it.review_reason = why
        it.updated_at = utcnow()
        it.project_revision = svc._bump(db, project, sys_actor, "open_item.resolved", "log_item", it.id, f"Checklist #{it.number} closed: {why}")
        db.add(LogItemHistory(project_id=project.id, item_id=it.id, item_revision=it.item_revision, status="resolved", text=it.text, changed_by=actor.user.id, note=why[:5000]))


def _drop_claim(db: Session, project: Project, art: Artifact) -> None:
    claim = db.get(EditingClaim, (project.id, art.id))
    if claim is not None:
        db.delete(claim)


def _refuse_if_editing(db: Session, actor: svc.Actor, project: Project, art: Artifact) -> None:
    claim = db.get(EditingClaim, (project.id, art.id))
    if claim is not None and claim.expires_at > utcnow() and claim.user_id != actor.user.id:
        who = db.get(svc.User, claim.user_id).display_name
        raise Conflict(f"{who} is editing {art.name}. Ask them to finish first.")


def archive_file(db: Session, actor: svc.Actor, project_id: Any, artifact_id: Any) -> dict:
    _person(actor)
    project, _ = svc._membership(db, actor, project_id, "write", lock=True)
    art = _any_file(db, project, artifact_id)
    if art.deleted_at is not None:
        raise NotFound("File not found.")
    if art.archived_at is None:
        _refuse_if_editing(db, actor, project, art)
        art.archived_at = utcnow()
        _drop_claim(db, project, art)
        db.flush()
        svc._bump(db, project, actor, "artifact.archived", "artifact", art.id, f"{actor.user.display_name} archived {art.name}")
        _close_empty_checks(db, project, actor, art, f"{art.name} was archived")
    return {"message": f"{art.name} is archived. Bring it back any time under People and setup."}


def delete_file(db: Session, actor: svc.Actor, project_id: Any, artifact_id: Any, typed_name: str) -> dict:
    _person(actor)
    project, _ = svc._membership(db, actor, project_id, "owner", lock=True)
    if project.archived_at is not None:
        raise Forbidden(svc.ARCHIVED)
    art = _any_file(db, project, artifact_id)
    if art.deleted_at is not None:
        raise NotFound("File not found.")
    if not _same_name(typed_name, art.name):
        raise Invalid("Nothing was deleted: the name you typed doesn't match the file's name.")
    _refuse_if_editing(db, actor, project, art)
    art.deleted_at, art.deleted_by = utcnow(), actor.user.id
    _drop_claim(db, project, art)
    db.flush()
    svc._bump(db, project, actor, "artifact.deleted", "artifact", art.id, f"{actor.user.display_name} moved {art.name} to the trash")
    _close_empty_checks(db, project, actor, art, f"{art.name} was deleted")
    return {"message": f"{art.name} is in the trash. An owner can restore it for {TRASH_DAYS} days."}


def restore_file(db: Session, actor: svc.Actor, project_id: Any, artifact_id: Any, recheck=None) -> dict:
    """Back from the archive (editors) or the trash (owners). The numbers are checked again,
    since models and documents may have moved on in the meantime."""
    _person(actor)
    project, role = svc._membership(db, actor, project_id, "write", lock=True)
    art = _any_file(db, project, artifact_id)
    if art.deleted_at is not None and role != "owner":
        raise Forbidden("Only the project owner can restore a deleted file.")
    if art.deleted_at is None and art.archived_at is None:
        return {"message": f"{art.name} is already in the project."}
    if _name_taken(db, project, art.name, art):
        raise Conflict(f"There's another file called {art.name} now. Rename that one first, then restore this one.")
    where = "trash" if art.deleted_at is not None else "archive"
    art.archived_at = art.deleted_at = art.deleted_by = None
    db.flush()
    svc._bump(db, project, actor, "artifact.restored", "artifact", art.id, f"{actor.user.display_name} restored {art.name} from the {where}")
    if recheck is not None:
        recheck(db, actor, project.id, {"artifact_id": str(art.id), "version": art.current_version}, "restored")
    return {"message": f"{art.name} is back."}


def set_aside(db: Session, actor: svc.Actor, project_id: Any) -> dict:
    """Archived and deleted files, for the setup page."""
    project, _ = svc._membership(db, actor, project_id, "read")
    arts = db.scalars(
        select(Artifact).where(Artifact.project_id == project.id, Artifact.archived_at.is_not(None) | Artifact.deleted_at.is_not(None)).order_by(Artifact.name)
    ).all()
    return {
        "archived": [{"artifact_id": str(a.id), "name": a.name, "version": a.current_version, "at": svc._iso(a.archived_at)} for a in arts if a.deleted_at is None],
        "deleted": [{"artifact_id": str(a.id), "name": a.name, "version": a.current_version, "at": svc._iso(a.deleted_at), "days_left": _left(a.deleted_at)} for a in arts if a.deleted_at is not None],
    }


# ---------------------------------------------------------------- removing for good


def purge(transaction, storage, now: datetime | None = None) -> dict[str, int]:
    """Remove what has been in the trash for TRASH_DAYS. Stored contents are shared by hash
    between versions and projects, so one is erased only when nothing uses it any more. The
    rows go first: if the second half fails, a leftover file is harmless, but a missing one
    would not be."""
    cut = (now or utcnow()) - timedelta(days=TRASH_DAYS)
    with transaction() as db:
        gone = select(Artifact.id).outerjoin(Project, Project.id == Artifact.project_id).where((Artifact.deleted_at < cut) | (Project.deleted_at < cut))
        keys = set(db.scalars(select(ArtifactVersion.storage_key).where(ArtifactVersion.artifact_id.in_(gone))).all())
        projects = db.execute(delete(Project).where(Project.deleted_at < cut).execution_options(synchronize_session=False)).rowcount or 0
        files = db.execute(delete(Artifact).where(Artifact.deleted_at < cut).execution_options(synchronize_session=False)).rowcount or 0
    erased = 0
    if keys:
        with transaction() as db:
            # Uploads and backups hold this lock in shared mode until they finish, so nobody can
            # start using one of these contents between the check and the erase.
            db.execute(text("select pg_advisory_xact_lock(:k)"), {"k": svc.CONTENT_LOCK})
            used = set(db.scalars(select(ArtifactVersion.storage_key).where(ArtifactVersion.storage_key.in_(keys))).all())
            for key in sorted(keys - used):
                storage.delete(key)
                erased += 1
    if projects or files:
        log.info("trash emptied: %s projects, %s files, %s stored contents", projects, files, erased)
    return {"trashed_projects": projects, "trashed_files": files, "stored_contents": erased}
