"""Data for the Workbench project page: the shared-session timeline, the left navigation and
the file inspector. Read-only; every function checks access through services.

The timeline merges what the project already records (events, log items, file versions with
their change checks) with connector reads (context receipts), so people see one story of who
did what and why, including what each person's AI did.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from . import services as svc
from .models import Artifact, ArtifactVersion, ContextReceipt, Event, LogItem, Project, User

SHEET_EXT = (".xlsx", ".xlsm")
_VERSION_IN_SUMMARY = re.compile(r" v(\d+)$")
CAUGHT_UP_GAP = timedelta(minutes=20)
MAX_CHANGES_SHOWN = 6


def fmt(value: Any, shown_as: str = "") -> str:
    """A cell value as people would write it."""
    if shown_as == "percent" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return fmt(round(value * 100, 6)) + "%"  # Excel keeps 12% as 0.12
    if value is None:
        return "(empty)"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if value.is_integer():
            return f"{int(value):,}"
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    text = str(value)
    return text if len(text) <= 40 else text[:39] + "…"


def initials(name: str) -> str:
    parts = [p for p in re.split(r"[\s._-]+", name) if p]
    return ((parts[0][0] + (parts[1][0] if len(parts) > 1 else parts[0][1:2])) if parts else "?").upper()


def who(name: str, via: str) -> dict:
    """How an actor is shown: a person, that person's AI, or Relay itself."""
    if via == "system":
        return {"label": "Relay", "kind": "relay", "initials": "R"}
    if via == "connector":
        return {"label": f"{name}'s AI", "kind": "ai", "initials": "AI"}
    return {"label": name, "kind": "person", "initials": initials(name)}


def _is_sheet(name: str) -> bool:
    return name.lower().endswith(SHEET_EXT)


def _is_document(name: str) -> bool:
    from .provenance import is_document

    return is_document(name)


def _changes(ver: ArtifactVersion) -> list[dict]:
    out = []
    for c in (ver.analysis or {}).get("changes") or []:
        out.append({
            "cell": c.get("locator"),
            "label": c.get("label") or "",
            "before": fmt(c.get("old_value"), c.get("shown_as", "")),
            "after": fmt(c.get("new_value"), c.get("shown_as", "")),
            "kind": c.get("kind"),
        })
    return out


def _check_items(db, project: Project, statuses=("open", "resolved")) -> list[LogItem]:
    rows = db.scalars(
        select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item", LogItem.status.in_(statuses)).order_by(LogItem.number)
    ).all()
    return [i for i in rows if (i.source or {}).get("check")]


def _places(db, project: Project, item: LogItem, sources: svc.CheckSources | None = None) -> list[dict]:
    done = set((item.source or {}).get("done") or [])
    return [r | {"done": r["key"] in done, "item_id": str(item.id), "item_number": item.number, "item_revision": item.item_revision}
            for r in svc.stale_places(db, project, item, sources)]


# ------------------------------------------------------------------ navigation


def navigation(db, actor: svc.Actor, project_id: Any) -> dict:
    project, role = svc._membership(db, actor, project_id, "read")
    files = svc._files(db, project)
    open_places: dict[str, int] = {}
    model_open: dict[str, int] = {}
    checks = _check_items(db, project, statuses=("open",))
    sources = svc.CheckSources(db, project, checks)
    for item in checks:
        places = [p for p in _places(db, project, item, sources) if not p["done"]]
        for p in places:
            open_places[p["document"]] = open_places.get(p["document"], 0) + 1
        src = item.source or {}
        model_id = src.get("model_artifact_id") or src.get("artifact_id")
        model_open[model_id] = model_open.get(model_id, 0) + len(places)
    for f in files:
        f["stale_here"] = open_places.get(f["name"], 0)
        f["stale_elsewhere"] = model_open.get(f["artifact_id"], 0) if _is_sheet(f["name"]) else 0
        f["is_sheet"] = _is_sheet(f["name"])
    last_ai = dict(
        db.execute(
            select(ContextReceipt.user_id, ContextReceipt.at)
            .where(ContextReceipt.project_id == project.id, ContextReceipt.via == "connector")
            .order_by(ContextReceipt.at)
        ).all()
    )
    # An AI that saved something or read a picture is connected too, even if it never asked for the brief.
    for uid, at in db.execute(
        select(Event.actor_id, func.max(Event.at)).where(Event.project_id == project.id, Event.via == "connector").group_by(Event.actor_id)
    ).all():
        last_ai[uid] = max(at, last_ai.get(uid, at))
    state = svc.get_state(db, actor, project.id)
    editing = {f["editing"]["by"]: f["name"] for f in files if f["editing"]}
    people = []
    for m in state["members"]:
        at = last_ai.get(svc._uuid(m["user_id"]))
        people.append(m | {"initials": initials(m["name"]), "editing": editing.get(m["name"]), "ai_read_at": svc._iso(at) if at else None})
    drafts = db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.status == "draft")).all()
    ai_saves = [f for f in files if f["uploaded_via"] == "connector" and f["version"] > 1 and not f["agreed_by"]]
    return {
        "files": files,
        "people": people,
        "waiting": len(drafts) + len(ai_saves),
        "waiting_on_you": sum(1 for d in drafts if d.author_id != actor.user.id)
        + sum(1 for f in ai_saves if f["uploaded_by_id"] != str(actor.user.id)),
        "open_questions": db.scalar(
            select(func.count()).select_from(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item", LogItem.status == "open")
        ),
        "role": role,
    }


# ------------------------------------------------------------------ timeline


def timeline(db, actor: svc.Actor, project_id: Any, limit: int = 120) -> dict:
    project, role = svc._membership(db, actor, project_id, "read")
    events = db.scalars(
        select(Event).where(Event.project_id == project.id).order_by(Event.seq.desc()).limit(limit)
    ).all()[::-1]
    names: dict = {}

    def name_of(uid) -> str:
        if uid not in names:
            names[uid] = db.get(User, uid).display_name
        return names[uid]

    entries: list[dict] = []
    # All the notes these events mention, in one question instead of one each.
    mentioned = {svc._uuid(e.ref_id) for e in events if e.ref_type == "log_item"}
    items: dict[str, LogItem | None] = {
        str(i.id): i for i in db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.id.in_(mentioned)))
    }

    def item(ref_id: str) -> LogItem | None:
        if ref_id not in items:
            try:
                items[ref_id] = db.scalar(select(LogItem).where(LogItem.project_id == project.id, LogItem.id == svc._uuid(ref_id)))
            except Exception:
                items[ref_id] = None
        return items[ref_id]

    sources = svc.CheckSources(db, project, [i for i in items.values() if (i.source or {}).get("check")])
    saved = {(svc._uuid(e.ref_id), int(m.group(1))) for e in events
             if e.type == "artifact.version.published" and (m := _VERSION_IN_SUMMARY.search(e.summary))}
    versions = svc.versions_by_number(db, project, list(saved))
    files = {a.id: a for a in db.scalars(select(Artifact).where(Artifact.project_id == project.id))}

    discussion: dict = {}
    for n in db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "note")).all():
        about = (n.source or {}).get("about")
        if about:
            k = (about.get("artifact_id"), about.get("version"))
            discussion[k] = discussion.get(k, 0) + 1
    replaced_by: dict[str, dict] = {}
    for v, a in db.execute(
        select(ArtifactVersion, Artifact).join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
        .where(ArtifactVersion.project_id == project.id, ArtifactVersion.review.is_not(None), Artifact.archived_at.is_(None), Artifact.deleted_at.is_(None))
    ).all():
        for x in (v.review or {}).get("replaces") or []:
            replaced_by[x] = {"name": a.name, "version": v.version, "agreed": bool((v.review or {}).get("agreed"))}

    for e in events:
        base = {"at": e.at, "seq": e.seq, "who": who(name_of(e.actor_id), e.via)}
        t = e.type
        if t == "artifact.version.published":
            art = files.get(svc._uuid(e.ref_id))
            m = _VERSION_IN_SUMMARY.search(e.summary)
            ver = None
            if art is not None and art.archived_at is None and art.deleted_at is None and m:
                ver = versions.get((art.id, int(m.group(1))))
            if ver is None:
                entries.append(base | {"type": "line", "text": e.summary})
                continue
            changes = _changes(ver)
            rv = ver.review or {}
            agreed = [a["name"] for a in rv.get("agreed") or []]
            agreed_shown = [a["name"] + (" through their AI" if a.get("via") == "connector" else "") for a in rv.get("agreed") or []]
            reps = [r for r in (item(x) for x in rv.get("replaces") or []) if r is not None]
            entries.append(base | {
                "type": "version",
                "via": ver.uploaded_via,
                "agreed": agreed_shown,
                "mine": ver.uploaded_by == actor.user.id,
                "confirmed": rv.get("own", {}).get("name") if rv.get("own") else None,
                "can_agree": (ver.uploaded_via == "connector" and role in ("owner", "editor")
                              and (not rv.get("own") if ver.uploaded_by == actor.user.id else actor.user.display_name not in agreed)),
                "replaces": [{"number": r.number, "status": r.status, "text": r.text} for r in reps],
                "discussion": discussion.get((str(art.id), ver.version), 0),
                "artifact_id": str(art.id),
                "name": art.name,
                "version": ver.version,
                "note": ver.note,
                "changes": changes[:MAX_CHANGES_SHOWN],
                "more_changes": max(0, len(changes) - MAX_CHANGES_SHOWN),
                "summary": (ver.analysis or {}).get("summary"),
                "ai_text": (ver.analysis or {}).get("ai_text") or [],
                "failed": ver.analysis_status == "failed",
            })
        elif t.endswith(".created") and e.ref_type == "log_item":
            it = item(e.ref_id)
            if it is None:
                continue
            if it.kind == "open_item" and (it.source or {}).get("check"):
                places = _places(db, project, it, sources)
                src = it.source or {}
                entries.append(base | {
                    "type": "check",
                    "item_id": str(it.id),
                    "number": it.number,
                    "status": it.status,
                    "places": places,
                    # Closed isn't the same as fixed: a newer check may have replaced this one.
                    "closed_as": None if it.status == "open" else "all fixed" if places and all(p["done"] for p in places)
                    else (it.review_reason or "closed") if (it.review_reason or "").startswith("replaced by #") else "closed",
                    "to_update": sum(1 for p in places if p.get("confidence") == "definite"),
                    "to_check": sum(1 for p in places if p.get("confidence") != "definite"),
                    "artifact_id": src.get("model_artifact_id") or src.get("artifact_id"),
                })
            else:
                entries.append(base | {
                    "type": "item",
                    "item_id": str(it.id),
                    "number": it.number,
                    "kind": it.kind,
                    "status": it.status,
                    "text": it.text,
                    "reason": it.reason,
                    "item_revision": it.item_revision,
                    "mine": it.author_id == actor.user.id,
                    "replaced_by": replaced_by.get(str(it.id)),
                    "about": (it.source or {}).get("about"),
                    "review_reason": it.review_reason,
                })
        elif e.ref_type == "log_item":
            it = item(e.ref_id)
            label = {"decision": "decision", "finding": "finding", "open_item": "open question", "note": "note"}.get(it.kind if it else "", "item")
            verb = t.rsplit(".", 1)[-1]
            verbs = {"accepted": "agreed to", "rejected": "declined", "resolved": "closed", "open": "reopened"}
            is_check = it is not None and it.kind == "open_item" and (it.source or {}).get("check")
            if it is not None and verb == "rejected" and (it.review_reason or "").startswith("Replaced by"):
                entries.append(base | {"type": "line", "text": f"set aside {label} #{it.number}: {it.review_reason[0].lower()}{it.review_reason[1:]}", "prefix_who": True})
            elif it is not None and not is_check and verb in verbs:
                entries.append(base | {"type": "line", "text": f"{verbs[verb]} {label} #{it.number}", "prefix_who": True})
            else:  # the stored summary already names the person
                entries.append(base | {"type": "line", "text": e.summary, "prefix_who": False})
        else:
            entries.append(base | {"type": "line", "text": e.summary, "prefix_who": False})

    # Connector reads: "Alex's AI caught up". One line per burst of reads.
    since = events[0].at if events else None
    q = select(ContextReceipt).where(ContextReceipt.project_id == project.id, ContextReceipt.via == "connector").order_by(ContextReceipt.at)
    if since is not None:
        q = q.where(ContextReceipt.at >= since)
    last: dict = {}
    for r in db.scalars(q).all():
        prev = last.get(r.user_id)
        last[r.user_id] = r.at
        if prev is not None and r.at - prev < CAUGHT_UP_GAP:
            continue
        entries.append({"at": r.at, "seq": None, "who": who(name_of(r.user_id), "connector"), "type": "caught_up"})

    entries.sort(key=lambda x: x["at"])
    for x in entries:
        x["at_iso"] = svc._iso(x["at"])
        x["day"] = x["at"].date().isoformat()
    return {"entries": entries, "revision": project.revision, "can_write": role in ("owner", "editor")}


# ------------------------------------------------------------------ inspector


def inspector(db, actor: svc.Actor, project_id: Any, artifact_id: str | None, tab: str) -> dict | None:
    project, role = svc._membership(db, actor, project_id, "read")
    arts = svc.live(db, project)
    if not arts:
        return None
    art = None
    if artifact_id:
        art = next((a for a in arts if str(a.id) == artifact_id), None)
    if art is None:
        latest = db.scalar(
            select(Event).where(Event.project_id == project.id, Event.type == "artifact.version.published").order_by(Event.seq.desc()).limit(1)
        )
        art = next((a for a in arts if latest is not None and str(a.id) == latest.ref_id), None) or sorted(arts, key=lambda a: a.name)[0]
    ver = db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == art.current_version))
    info = svc._version_dict(db, art, ver)
    tab = tab if tab in ("changes", "stale", "versions") or (tab in ("numbers", "ready") and _is_document(art.name)) else "changes"
    places: list[dict] = []
    listed: set[tuple] = set()
    # Open checklists first. A closed one only adds what was ticked on it: its other places were
    # either taken over by a newer checklist or no longer matter.
    checks = _check_items(db, project)
    sources = svc.CheckSources(db, project, checks)
    for it in sorted(checks, key=lambda i: (i.status != "open", -i.number)):
        src = it.source or {}
        mine = str(art.id) in (src.get("artifact_id"), src.get("model_artifact_id"))
        model = src.get("model_artifact_id") or src.get("artifact_id")
        for p in _places(db, project, it, sources):
            if (it.status != "open" and not p["done"]) or (model, p["key"]) in listed:
                continue
            if (_is_sheet(art.name) and mine) or p.get("document") == art.name:
                listed.add((model, p["key"]))
                places.append(p)
    analysis = ver.analysis or {}
    ready = None
    if _is_document(art.name):
        from . import readiness

        ready = readiness.last(db, project, art)
    return {
        "ready": ready,
        "file": info | {"is_sheet": _is_sheet(art.name), "is_document": _is_document(art.name), "who": who(info["uploaded_by"], info["uploaded_via"])},
        "tab": tab,
        "changes": _changes(ver),
        "summary": analysis.get("summary"),
        "compared_to": analysis.get("compared_to_version"),
        "checked_against": analysis.get("checked_against") or analysis.get("documents_checked") or [],
        "places": places,
        "open_places": sum(1 for p in places if not p["done"]),
        "versions": svc.list_versions(db, actor, project.id, art.id) if tab == "versions" else [],
        "can_write": role in ("owner", "editor"),
        "editing": next((f["editing"] for f in svc._files(db, project) if f["artifact_id"] == str(art.id)), None),
    }
