"""Where a document's numbers come from: the deterministic matcher over the project's current
files, the cell's history from the stored change checks, and the cells people confirmed."""

from __future__ import annotations

import logging
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from relay_artifacts import before, find_stale_references, trace_numbers
from relay_artifacts.trace import Link

from . import analysis
from . import services as svc
from .errors import Forbidden, Invalid, NotFound
from .models import Artifact, ArtifactVersion, NumberLink, Project, User
from .reader import batch, extract_document, extract_workbook, unread_parts

log = logging.getLogger("relay.provenance")

CELL_MAX = 300


class _Recent:
    """Parsed files, kept for a while. A saved version never changes, so an entry can't go stale."""

    def __init__(self, size: int):
        self.size, self.items, self.lock = size, OrderedDict(), threading.Lock()

    def get(self, key, make):
        with self.lock:
            if key in self.items:
                self.items.move_to_end(key)
                return self.items[key]
        value = make()
        with self.lock:
            self.items[key] = value
            while len(self.items) > self.size:
                self.items.popitem(last=False)
        return value


_docs, _books, _olds, _traces = _Recent(24), _Recent(8), _Recent(24), _Recent(24)


def is_document(name: str) -> bool:
    return analysis._ext(name) in analysis.DOC_EXT


def _current(db: Session, art: Artifact) -> ArtifactVersion:
    return analysis._version(db, art, art.current_version)


def _read_document(storage, ver: ArtifactVersion, name: str):
    def make():
        with tempfile.TemporaryDirectory(prefix="relay-") as d:
            p = analysis._materialize(storage, ver, name, Path(d))
            return extract_document(p), unread_parts(p)

    return _docs.get(ver.id, make)


def _read_book(storage, ver: ArtifactVersion, name: str):
    def make():
        with tempfile.TemporaryDirectory(prefix="relay-") as d:
            return extract_workbook(analysis._materialize(storage, ver, name, Path(d)))

    return _books.get(ver.id, make)


def _old_values(db: Session, storage, sheet: Artifact, ver: ArtifactVersion, book):
    def make():
        with tempfile.TemporaryDirectory(prefix="relay-") as d:
            return analysis._earlier_values(db, storage, sheet, ver, book, Path(d))

    return _olds.get(ver.id, make)


def trace(db: Session, storage, project: Project, art: Artifact) -> dict:
    """Every number in the document's current version, with its status and possible sources."""
    with batch():  # one reading process for all the files this needs
        return _trace(db, storage, project, art)


def _trace(db: Session, storage, project: Project, art: Artifact) -> dict:
    if not is_document(art.name):
        raise Invalid(f"Relay reads numbers in .pptx, .docx, .md and .txt files, not in {art.name}.")
    ver = _current(db, art)
    try:
        blocks, unread = _read_document(storage, ver, art.name)
    except Exception as exc:
        log.warning("could not read %s v%s: %s", art.name, ver.version, type(exc).__name__)
        raise Invalid(f"Relay can't read {art.name} v{ver.version}, so its numbers can't be checked.") from exc
    books, sheets, models, problems = {}, {}, [], []
    for sheet in svc.live(db, project):
        if analysis._ext(sheet.name) not in analysis.SHEET_EXT:
            continue
        sv = _current(db, sheet)
        try:
            book = _read_book(storage, sv, sheet.name)
            books[sheet.name] = book
            sheets[sheet.name] = (sheet, sv)
            models.append({"artifact_id": str(sheet.id), "name": sheet.name, "version": sv.version})
            if any(c.cache_missing for c in book.cells.values()):
                problems.append(f"{sheet.name} v{sv.version} has formulas without a saved result. Open it in Excel, save it, and upload it again to check those.")
        except Exception as exc:
            books.pop(sheet.name, None)
            log.warning("could not read %s v%s: %s", sheet.name, sv.version, type(exc).__name__)
            problems.append(f"{sheet.name} v{sv.version} can't be read, so it wasn't used.")
    # Matching a long deck takes a second or two, so keep the answer until a file or a link changes.
    def stale() -> dict:
        return {n: find_stale_references(_old_values(db, storage, s, v, books[n]), books[n], blocks) for n, (s, v) in sheets.items() if v.version > 1}

    names = {m["artifact_id"]: m["name"] for m in models}
    links = {
        x.key: Link(names.get(str(x.model_id)), x.cell, x.label)
        for x in db.scalars(select(NumberLink).where(NumberLink.artifact_id == art.id)).all()
        if x.model_id is None or str(x.model_id) in names
    }
    return {
        "file": art.name, "artifact_id": str(art.id), "version": ver.version, "models": models,
        "numbers": _traces.get(
            (ver.id, tuple(sorted((m["name"], m["artifact_id"], m["version"]) for m in models)), tuple(sorted((k, x.model or "", x.cell or "", x.label) for k, x in links.items()))),
            lambda: trace_numbers(blocks, books, stale(), links),
        ),
        "unread": unread, "problems": problems,
    }


ORDER = {"old": 0, "check": 1, "none": 2, "match": 3, "outside": 4}


def counts(traced: dict) -> dict[str, int]:
    out = dict.fromkeys(ORDER, 0)
    for t in traced["numbers"]:
        out[t.status] += 1
    return out


def cell_history(db: Session, project: Project, model: str, cell: str) -> dict:
    """Who last changed the cell, why, and who agreed, from the stored change checks."""
    art = next((a for a in svc.live(db, project) if a.name == model), None)
    if art is None:
        return {}
    vers = db.scalars(select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id).order_by(ArtifactVersion.version.desc())).all()
    sure = True
    for v in vers:
        a = v.analysis or {}
        ch = next((c for c in a.get("changes") or [] if c.get("locator") == cell), None)
        if ch is None and v.version > 1:
            # A list that was cut short, or a check that failed, can hide a change.
            sure = sure and not a.get("changes_truncated") and v.analysis_status == "done"
            was = before(a.get("moved"), cell)  # rows above may have been added in this version
            if was is None:
                return {}
            cell = was
            continue
        info = svc._version_dict(db, art, v)
        return {
            "artifact_id": str(art.id), "version": v.version, "by": svc.ai_label(info["uploaded_by"], v.uploaded_via), "at": info["uploaded_at"], "why": v.note or "",
            "agreed_by": info["agreed_by"], "first": ch is None, "sure": sure,
            "before": ch.get("old_value") if ch else None, "after": ch.get("new_value") if ch else None,
        }
    return {}


def describe(db: Session, project: Project, art: Artifact, t, history: bool = True) -> dict:
    link = db.scalar(select(NumberLink).where(NumberLink.artifact_id == art.id, NumberLink.key == t.key)) if t.confirmed else None
    return {
        "id": t.id, "text": t.text, "place": analysis._short(t.locator), "locator": t.locator, "snippet": t.snippet, "status": t.status, "reason": t.reason,
        "suggested": t.suggested, "more_sources": t.more_sources,
        "confirmed_by": db.get(User, link.confirmed_by).display_name if link else None,
        "sources": [
            {"model": s.model, "cell": s.cell, "label": s.label, "column": s.header, "value": s.shown, "formula": s.formula, "agrees": s.how != "differs"}
            | ({"last_change": cell_history(db, project, s.model, s.cell)} if history else {})
            for s in t.sources
        ],
    }


def confirm(db: Session, storage, actor: svc.Actor, project_id: Any, artifact_id: Any, number_id: str, choice: str, model: str = "", cell: str = "") -> dict:
    """A person says which cell a number comes from ("cell"), that it isn't from a model
    ("outside"), or takes that back ("clear"). Never an AI: this is the person's judgment."""
    if not actor.is_person_session:
        raise Forbidden("Only a signed-in person can confirm where a number comes from.")
    project, _ = svc._membership(db, actor, project_id, "write", lock=True)
    art = svc._artifact(db, project, artifact_id)
    traced = trace(db, storage, project, art)
    t = next((x for x in traced["numbers"] if x.id == number_id), None)
    if t is None:
        raise NotFound("That number isn't in the current version any more. Open the Numbers tab again.")
    if choice not in ("cell", "outside", "clear"):
        raise Invalid("Pick a cell, or say it isn't from a model.")
    values: dict[str, Any] = {"model_id": None, "cell": None, "label": ""}
    if choice == "cell":
        m = next((x for x in traced["models"] if x["name"] == model), None)
        if m is None:
            raise NotFound(f"There's no model called {svc._clip(model, 80)} in this project.")
        sheet = db.get(Artifact, svc._uuid(m["artifact_id"]))
        book = _read_book(storage, _current(db, sheet), sheet.name)
        hit = _find_cell(book, cell)
        if hit is None:
            raise Invalid(f"{sheet.name} has no number in {svc._clip(cell.strip(), 60) or 'that cell'}. Write it like Valuation!F20.")
        values = {"model_id": sheet.id, "cell": hit.locator, "label": hit.label}
        said = f"{t.text} comes from {hit.locator} in {sheet.name}"
    else:
        said = f"{t.text} doesn't come from a model" if choice == "outside" else f"the source of {t.text} is open again"
    db.execute(delete(NumberLink).where(NumberLink.artifact_id == art.id, NumberLink.key == t.key))
    if choice != "clear":
        db.add(NumberLink(project_id=project.id, artifact_id=art.id, key=t.key, confirmed_by=actor.user.id, **values))
    svc._bump(db, project, actor, "number.confirmed", "artifact", art.id, svc._clip(f"{actor.user.display_name}: in {art.name} {analysis._short(t.locator)}, {said}", 480))
    return {"message": f"Saved: {said}."}


def _find_cell(book, typed: str):
    want = typed.strip().replace("$", "").replace("'", "").casefold()
    if not want or len(want) > CELL_MAX:
        return None
    hits = [c for k, c in book.cells.items() if k.replace("'", "").casefold() == want]
    if not hits and "!" not in want:
        hits = [c for k, c in book.cells.items() if k.rsplit("!", 1)[1].casefold() == want]
    hits = [c for c in hits if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)]
    return hits[0] if len(hits) == 1 else None
