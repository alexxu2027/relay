"""The "ready to send" check for a deck or write-up.

"Not ready": it quotes old numbers, or a model behind it has a change no teammate agreed with.
Everything else is something to look at. The check only reports. It never blocks a download, and
nobody can mark a finding as fine: fix the cause (or confirm a number's source) and check again.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import analysis, provenance
from . import services as svc
from .models import Artifact, ArtifactVersion, EditingClaim, LogItem, NumberLink, PictureReading, Project, ProjectMember, User, utcnow

MAX_LISTED = 12


def _versions(db: Session, art: Artifact) -> list[ArtifactVersion]:
    return list(db.scalars(select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id).order_by(ArtifactVersion.version.desc())).all())


def _questions(db: Session, project: Project) -> list[LogItem]:
    """Open questions people or AIs asked. Relay's own checklists are covered by the numbers."""
    rows = db.scalars(
        select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item", LogItem.status.in_(("open", "draft"))).order_by(LogItem.number)
    ).all()
    return [i for i in rows if not (i.source or {}).get("check")]


def _fingerprint(db: Session, project: Project, art: Artifact) -> tuple[str, dict[str, str]]:
    """Everything the answer depends on, and the current file versions by name. People starting or
    finishing an edit isn't part of it: that changes by the minute, and the result gives its time."""
    files = [a for a in svc.live(db, project) if a.id == art.id or analysis._ext(a.name) in analysis.SHEET_EXT]
    names = {str(a.id): f"{a.name} v{a.current_version}" for a in files}
    agreed = [
        [str(a.id), v.version, len((v.review or {}).get("agreed") or [])]
        for a in files if a.id != art.id for v in _versions(db, a) if (v.review or {}).get("agreed")
    ]
    links = [[x.key, str(x.model_id), x.cell] for x in db.scalars(select(NumberLink).where(NumberLink.artifact_id == art.id).order_by(NumberLink.key)).all()]
    read = sorted(str(r) for r in db.scalars(select(PictureReading.id).where(PictureReading.artifact_id == art.id)).all())
    people = sorted(str(m) for m in db.scalars(select(ProjectMember.user_id).where(ProjectMember.project_id == project.id, ProjectMember.role.in_(("owner", "editor")))).all())
    parts = [sorted(names.items()), sorted(agreed), links, [[i.number, i.item_revision] for i in _questions(db, project)], people] + ([read] if read else [])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest(), names


def _unagreed(db: Session, project: Project, model: Artifact, actor: svc.Actor) -> dict | None:
    """The changes to a model since a teammate last agreed with a version of it."""
    waiting = []
    for v in _versions(db, model):
        if v.version == 1 or (v.review or {}).get("agreed"):
            break
        a = v.analysis or {}
        if v.analysis_status == "done" and not a.get("changes"):
            continue  # formatting only
        waiting.append(v)
    if not waiting:
        return None
    last = waiting[0]
    can = set(db.scalars(select(ProjectMember.user_id).where(ProjectMember.project_id == project.id, ProjectMember.role.in_(("owner", "editor")))).all())
    who = svc.ai_label(db.get(User, last.uploaded_by).display_name, last.uploaded_via)
    many = f"versions {waiting[-1].version} to {last.version}" if len(waiting) > 1 else f"version {last.version}"
    return {
        "kind": "unagreed", "artifact_id": str(model.id), "version": last.version, "saved_by_id": str(last.uploaded_by), "nobody_else": not (can - {last.uploaded_by}),
        "text": f"No teammate has agreed with {many} of {model.name}, last saved by {who}" + (f": {svc._clip(last.note, 200)}" if last.note else "") + ".",
    }


def check(db: Session, storage, actor: svc.Actor, project: Project, art: Artifact) -> dict:
    traced = provenance.trace(db, storage, project, art)
    by: dict[str, list] = {}
    for t in traced["numbers"]:
        by.setdefault(t.status, []).append(t)
    stop: list[dict] = []
    look: list[dict] = []

    def number(t, text: str) -> dict:
        return {"kind": "number", "status": t.status, "number": t.id, "text": f"{analysis._short(t.locator)} says {t.text}{text}"}

    old = by.get("old", [])
    stop += [number(t, f", and the model now says {t.suggested}" if t.suggested else ", which is out of date") for t in old[:MAX_LISTED]]
    if len(old) > MAX_LISTED:
        stop.append({"kind": "numbers", "status": "old", "text": f"{len(old) - MAX_LISTED} more old numbers."})
    pictured = [t for t in by.get("check", []) if t.read_by and t.suggested]
    by["check"] = [t for t in by.get("check", []) if t not in pictured]
    look += [number(t, f", and the model now says {t.suggested}. An AI read this in a picture, so look at the picture") for t in pictured[:MAX_LISTED]]
    if len(pictured) > MAX_LISTED:
        look.append({"kind": "numbers", "status": "check", "text": f"{len(pictured) - MAX_LISTED} more numbers in pictures that look old."})
    behind = {s.model for t in traced["numbers"] if t.status in ("match", "old") and not t.read_by for s in t.sources}
    models = [a for a in svc.live(db, project) if a.name in behind]
    for m in models:
        w = _unagreed(db, project, m, actor)
        if w is not None:
            (look if w["nobody_else"] else stop).append(w)
    for status, one, several in (
        ("check", "number needs a person to pick or confirm its source", "numbers need a person to pick or confirm their source"),
        ("none", "number has no match in a model", "numbers have no match in a model"),
    ):
        n = len(by.get(status, []))
        if n:
            look.append({"kind": "numbers", "status": status, "text": f"{n} {one if n == 1 else several}."})
    for i in _questions(db, project)[:MAX_LISTED]:
        look.append({"kind": "question", "text": f"Open question #{i.number}: {svc._clip(i.text, 200)}"})
    left = len(_questions(db, project)) - MAX_LISTED
    if left > 0:
        look.append({"kind": "question", "text": f"{left} more open questions."})
    for a in [art, *models]:
        claim = db.get(EditingClaim, (project.id, a.id))
        if claim is not None and claim.expires_at > utcnow():
            look.append({"kind": "editing", "text": f"{db.get(User, claim.user_id).display_name} is editing {a.name}."})
    if not traced["models"]:
        look.append({"kind": "unread", "text": "There's no Excel model in this project to check the numbers against."})
    look += [{"kind": "unread", "text": f"Not checked: {u}."} for u in traced["unread"]]
    look += [{"kind": "unread", "text": p} for p in traced["problems"]]
    ver = provenance._current(db, art)
    if (ver.analysis or {}).get("ai_text"):
        look.append({"kind": "ai_text", "text": f"{art.name} has text that seems written to steer an AI."})
    good = len(by.get("match", []))
    return {
        "ready": not stop, "stop": stop, "look": look,
        "checked": [f"{art.name} v{traced['version']}"] + [f"{m['name']} v{m['version']}" for m in traced["models"]],
        "matches": good, "numbers": len(traced["numbers"]),
    }


def run(db: Session, storage, actor: svc.Actor, project_id: Any, artifact_id: Any) -> dict:
    """A person presses the button: check, and keep the result for the team to see."""
    project, _ = svc._membership(db, actor, project_id, "write", lock=True)
    art = svc._artifact(db, project, artifact_id)
    result = check(db, storage, actor, project, art)
    print_, names = _fingerprint(db, project, art)
    art.ready_check = {"at": svc._iso(utcnow()), "by": actor.user.display_name, "fingerprint": print_, "files": names, "result": result}
    doubts = any(x["kind"] in ("number", "unread") for x in result["look"])
    said = ("nothing certain stands in the way, but there are things to look at" if doubts else "nothing stands in the way") if result["ready"] else f"not ready, {len(result['stop'])} to fix"
    svc._bump(db, project, actor, "artifact.ready_checked", "artifact", art.id, svc._clip(f"{actor.user.display_name} checked if {art.name} v{art.current_version} is ready to send: {said}", 480))
    return result


def last(db: Session, project: Project, art: Artifact) -> dict | None:
    """The kept result, and whether anything it depends on has changed since."""
    kept = art.ready_check
    if not kept:
        return None
    now, names = _fingerprint(db, project, art)
    changed = []
    if now != kept["fingerprint"]:
        before = kept.get("files") or {}
        changed = [f"{n} is new" if k not in before else f"{before[k]} is now {n}" for k, n in names.items() if before.get(k) != n]
        changed += [f"{n} is gone" for k, n in before.items() if k not in names]
        changed = changed or ["an agreement, a question, a confirmed number, a picture that was read or the team changed"]
    return kept["result"] | {"at": kept["at"], "by": kept["by"], "changed": changed}
