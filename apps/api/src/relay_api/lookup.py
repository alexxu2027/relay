"""`search` and `fetch`: the two reading tools some AI apps look for by name (ChatGPT's deep
research and company knowledge). The shapes of the results are fixed by those apps."""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import analysis, provenance
from . import services as svc
from .errors import NotFound
from .models import Artifact, LogItem, Project, User
from .reader import batch

log = logging.getLogger("relay.lookup")
MAX_RESULTS = 20
WORD = re.compile(r"[\w$%.]+")
MAX_TEXT = 60_000


def _words(query: str) -> list[str]:
    return [w for w in WORD.findall((query or "").casefold()) if len(w) > 1 or w.isdigit()][:20]


def _file_lines(db: Session, storage, art: Artifact) -> list[str]:
    ver, ext = provenance._current(db, art), analysis._ext(art.name)
    try:
        if ext in analysis.DOC_EXT:
            blocks, _ = provenance._read_document(storage, ver, art.name)
            return [f"{b.locator}: {b.text}" for b in blocks]
        if ext in analysis.SHEET_EXT:
            cells = provenance._read_book(storage, ver, art.name).cells.values()
            return [f"{c.locator}: {c.label + ' | ' if c.label else ''}{c.header + ' | ' if c.header else ''}{c.value}" + (f"  [{c.formula}]" if c.formula else "")
                    for c in cells if c.value is not None or c.formula]
    except Exception as exc:
        log.warning("could not read %s v%s: %s", art.name, ver.version, type(exc).__name__)
    return []


def search(db: Session, storage, actor: svc.Actor, base: str, query: str) -> dict[str, Any]:
    words, found = _words(query), []

    def score(text: str) -> int:
        t = text.casefold()
        part = [w for w in words if w in t]
        if not part:
            return 0
        whole = {w.strip(".") for w in WORD.findall(t)}  # so 15x finds "15x" before "115x"
        return sum(2 if w.strip(".") in whole else 1 for w in part)

    projects = svc.list_projects(db, actor)
    with batch():
        for p in projects:
            project = db.get(Project, svc._uuid(p["project_id"]))
            url = f"{base}/p/{project.id}"
            for art in svc.live(db, project):
                hits = max((score(line) for line in _file_lines(db, storage, art)), default=0) if words else 0
                hits = max(hits, score(art.name) * 2)
                if hits or not words:
                    found.append((hits, {"id": f"file/{project.id}/{art.id}", "title": f"{art.name} v{art.current_version}", "url": f"{url}?file={art.id}"}))
            for it in db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.status != "rejected").order_by(LogItem.number.desc())).all():
                hits = score(f"{it.text} {it.reason or ''}")
                if hits or not words:
                    kind = {"open_item": "question"}.get(it.kind, it.kind)
                    found.append((hits, {"id": f"note/{project.id}/{it.number}", "title": f"#{it.number} {kind} ({it.status}): {svc._clip(it.text, 90)}", "url": f"{url}?view=log"}))
    found.sort(key=lambda f: -f[0])
    # Always offered: the overview says what is current, which single notes don't.
    overview = [{"id": f"project/{p['project_id']}", "title": f"Overview of {p['name']}: current files, decisions, open questions", "url": f"{base}/p/{p['project_id']}"} for p in projects]
    return {"results": [f for _, f in found[: MAX_RESULTS - len(overview[:5])]] + overview[:5]}


def fetch(db: Session, storage, actor: svc.Actor, base: str, doc_id: str) -> dict[str, Any]:
    kind, _, rest = (doc_id or "").strip().partition("/")
    pid, _, which = rest.partition("/")
    if kind not in ("project", "file", "note") or not pid:
        raise NotFound("No such item. Use an id from search.")
    project, _ = svc._membership(db, actor, pid, "read")
    url, meta = f"{base}/p/{project.id}", {}
    if kind == "project":
        title, text = f"Overview of {project.name}", svc.get_context(db, actor, pid)["brief_markdown"]
    elif kind == "note":
        it = db.scalar(select(LogItem).where(LogItem.project_id == project.id, LogItem.number == int(which))) if re.fullmatch(r"\d{1,9}", which) else None
        if it is None:
            raise NotFound("No such note in this project.")
        title, url = f"#{it.number} {it.kind.replace('_', ' ')}", f"{url}?view=log"
        text = it.text + (f"\n\nReason: {it.reason}" if it.reason else "")
        meta = {"status": it.status, "by": svc.ai_label(db.get(User, it.author_id).display_name, it.via), "written": svc._iso(it.created_at)}
    else:
        art = svc._artifact(db, project, which)
        with batch():
            text = "\n".join(_file_lines(db, storage, art))
        title, url, meta = f"{art.name} v{art.current_version}", f"{url}?file={art.id}", {"version": str(art.current_version)}
        text = text or "Relay can't read the contents of this file."
    if len(text) > MAX_TEXT:
        text, meta = text[:MAX_TEXT], meta | {"cut_short": "true, use get_artifact_excerpt for the rest"}
    return {"id": doc_id, "title": title, "text": text, "url": url, "metadata": meta}


