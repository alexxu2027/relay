"""Upload-time change checks (C3), using the deterministic change tracker.

- New spreadsheet version: compare with the previous version, then look for the old values
  in the current version of every document in the project. Store the result on the version
  and open one log item listing the stale places.
- New document version: check it against the latest change of each spreadsheet and open an
  item if it still quotes superseded numbers.

Never raises: a file that can't be read is marked failed and the upload still succeeds.
Open items are created with via="system" and status "open"; people resolve them.
"""

from __future__ import annotations

import logging
import re
import tempfile
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from relay_artifacts import diff_workbooks, find_moves, find_stale_references, in_picture, plain_place

from . import pictures
from . import services as svc
from .models import Artifact, ArtifactVersion, LogItem, LogItemHistory, NumberLink, Project
from .reader import batch, extract_document, extract_workbook, scan_file

log = logging.getLogger("relay.analysis")

SHEET_EXT = {".xlsx", ".xlsm"}
DOC_EXT = {".pptx", ".docx", ".md", ".txt"}
MAX_LISTED = 12
MAX_STORED_CHANGES = 500
MAX_HISTORY = 20  # earlier versions searched for old numbers


def _ext(name: str) -> str:
    return Path(name).suffix.lower()


def _materialize(storage, ver: ArtifactVersion, name: str, tmp: Path) -> Path:
    """Parsers need a real file with the right extension. Copies into a private temp dir."""
    p = tmp / f"{ver.id}{_ext(name)}"
    p.write_bytes(storage.get(ver.storage_key))
    return p


def _version(db: Session, art: Artifact, number: int) -> ArtifactVersion | None:
    return db.scalar(select(ArtifactVersion).where(ArtifactVersion.artifact_id == art.id, ArtifactVersion.version == number))


_TABLE_CELL = re.compile(r" r(\d+)c(\d+)$")


def _short(locator: str) -> str:
    """Turn an extractor locator into words a person can find in the file.
    Shape names ("TextBox 3") mean nothing to people, so slides keep only the part that helps:
    speaker notes, or a table cell's row and column."""
    if picture := plain_place(locator):
        return picture
    if not locator.startswith("slide "):
        return locator
    slide, _, part = locator.partition(", ")
    if part == "speaker notes":
        return f"{slide} speaker notes"
    cell = _TABLE_CELL.search(part)
    if cell and part[: cell.start()].endswith(" chart"):
        return f"{slide} chart, point {int(cell.group(1)) - 1} of series {int(cell.group(2)) - 1}"
    if cell:
        return f"{slide} table row {cell.group(1)}, column {cell.group(2)}"
    return slide


def _unique(parts: list[str]) -> list[str]:
    """Merge identical lines (two text boxes on one slide quoting the same number) into one with a count."""
    counts: dict[str, int] = {}
    for p in parts:
        counts[p] = counts.get(p, 0) + 1
    return [p if n == 1 else f"{p} ({n} places)" for p, n in counts.items()]


def _describe(stale: list, source_name: str) -> str:
    definite = [s for s in stale if s.confidence == "definite"]
    review = [s for s in stale if s.confidence == "review"]
    parts = _unique([f"{s.document} {_short(s.locator)} still says {s.matched_text} (now {s.suggested})" for s in definite])
    text = f"Old numbers from {source_name} still appear: " + "; ".join(parts[:MAX_LISTED]) if parts else f"Possible old numbers from {source_name}"
    if len(parts) > MAX_LISTED:
        text += f"; and {len(parts) - MAX_LISTED} more"
    if review:
        r = _unique([f"{s.document} {_short(s.locator)} {s.matched_text}" for s in review])
        text += ". Needs a person to check: " + "; ".join(r[:MAX_LISTED])
    return text + "."


def _n(count: int, word: str) -> str:
    """A count with the right plural, so people never read "place(s)"."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _stale_summary(stale: list, unread: int = 0) -> str:
    """Count definite and to-check places separately, matching how the open item lists them."""
    definite = sum(1 for s in stale if s.confidence == "definite")
    review = len(stale) - definite
    not_read = f"{_n(unread, 'picture')} in documents hadn't been read" if unread else ""
    if not stale:
        return f"no old numbers found in documents so far, but {not_read}" if unread else "no document still quotes the old numbers"
    out = f"{_n(definite, 'place')} in documents to update" if definite else ""
    if review:
        out += (", " if out else "") + f"{review} to check"
    return out + (f"; {not_read}" if unread else "")


def _shown_as(change, new, old) -> dict:
    cell = new.cells.get(change.locator) or old.cells.get(change.locator)
    return {"shown_as": cell.shown_as} if cell is not None and cell.shown_as else {}


def _open_item(db: Session, project: Project, actor: svc.Actor, text: str, reason: str, source: dict) -> LogItem:
    number = (db.scalar(select(LogItem.number).where(LogItem.project_id == project.id).order_by(LogItem.number.desc()).limit(1)) or 0) + 1
    sys_actor = svc.Actor(user=actor.user, via="system", token=actor.token)
    item = LogItem(
        project_id=project.id, number=number, kind="open_item", status="open", text=text[:5000], reason=reason[:5000],
        author_id=actor.user.id, via="system", source=source, item_revision=1, project_revision=project.revision + 1,
    )
    db.add(item)
    db.flush()
    rev = svc._bump(db, project, sys_actor, "open_item.created", "log_item", item.id, f"#{number} stale numbers found")
    item.project_revision = rev
    db.add(LogItemHistory(project_id=project.id, item_id=item.id, item_revision=1, status="open", text=item.text, changed_by=actor.user.id, note="created by change check"))
    return item


def _earlier_values(db: Session, storage, sheet: Artifact, cur: ArtifactVersion, new_wb, tmp: Path) -> list:
    """Every earlier value of the cells that differ from the current version, newest first.
    Documents can lag several versions behind (the deck may still quote v1 when v3 lands), so
    checking only the previous version would miss them. A value that came back (v1 420, v2 365,
    v3 420) is current again and is not listed."""
    out, seen = [], set()
    for n in range(cur.version - 1, max(0, cur.version - 1 - MAX_HISTORY), -1):
        ver = _version(db, sheet, n)
        if ver is None:
            continue
        try:
            old_wb = extract_workbook(_materialize(storage, ver, sheet.name, tmp))
        except Exception as exc:
            log.warning("could not read %s v%s: %s", sheet.name, n, type(exc).__name__)
            continue
        for c in diff_workbooks(old_wb, new_wb):
            key = (c.locator, repr(c.old_value))
            if key not in seen:
                seen.add(key)
                out.append(c)
    return out


def _model_checks(db: Session, project: Project, sheet_id: str) -> list[LogItem]:
    rows = db.scalars(
        select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item", LogItem.status == "open")
    ).all()
    return [
        i for i in rows
        if (i.source or {}).get("check") and sheet_id in ((i.source or {}).get("artifact_id"), (i.source or {}).get("model_artifact_id"))
    ]


def _supersede(db: Session, project: Project, actor: svc.Actor, old_items: list[LogItem], new_item: LogItem | None, why: str) -> None:
    """Close older checks for the same model: the new check lists every place still out of
    date, against today's numbers. Ticks don't carry over: a tick on the old list meant "changed
    to the number that was current then", which may itself be out of date now."""
    sys_actor = svc.Actor(user=actor.user, via="system", token=actor.token)
    for it in old_items:
        it.status = "resolved"
        it.item_revision += 1
        note = f"replaced by #{new_item.number}" if new_item is not None else why
        it.review_reason = note
        db.add(LogItemHistory(project_id=project.id, item_id=it.id, item_revision=it.item_revision, status="resolved", text=it.text, changed_by=actor.user.id, note=note))
        summary = (f"Checklist #{it.number} replaced by #{new_item.number}, which uses the newest numbers" if new_item is not None
                   else f"Checklist #{it.number} closed: {why}")
        svc._bump(db, project, sys_actor, "open_item.resolved", "log_item", it.id, summary)


def _listed_places(db: Session, project: Project, sheet_id: str) -> set[str]:
    """Places still unticked on open checklists for a spreadsheet."""
    out = set()
    for it in _model_checks(db, project, sheet_id):
        done = set((it.source or {}).get("done") or [])
        out |= {p["key"] for p in svc.stale_places(db, project, it)} - done
    return out


def _tick_fixed(db: Session, project: Project, actor: svc.Actor, art: Artifact, ver: ArtifactVersion, blocks: list, unread: list, reread: set[str] | None = None) -> None:
    """A new version of a document: tick every open place in it that no longer has the old
    number (the text at that spot changed, or the spot is gone). A place in a picture stays open
    while the file has pictures nobody has read: the new one may have the same old number.
    `reread`: a picture was read, nothing was saved; these are its places that a second look took back."""
    text = {b.locator: b.text for b in blocks}
    why = f"{art.name} v{ver.version} saved" if reread is None else f"A picture in {art.name} was read"

    def settled(locator: str) -> bool:
        if not plain_place(locator):
            return reread is None
        return not unread or locator in (reread or ())

    items = db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item", LogItem.status == "open")).all()
    for it in items:
        if not (it.source or {}).get("check"):
            continue
        done = set((it.source or {}).get("done") or [])
        fixed = {
            p["key"] for p in svc.stale_places(db, project, it)
            if p["key"] not in done and settled(p.get("locator", "")) and p.get("document") == art.name and p.get("matched_text") not in text.get(p.get("locator"), "")
        }
        if fixed:
            svc.auto_tick_places(db, project, actor, it, fixed, why)


def _current_documents(db: Session, project: Project, storage, tmp: Path, exclude: Any = None) -> tuple[list, list[str], int]:
    blocks, names, unread = [], [], 0
    for art in svc.live(db, project):
        if _ext(art.name) not in DOC_EXT or art.id == exclude:
            continue
        ver = _version(db, art, art.current_version)
        if ver is None:
            continue
        try:
            for b in extract_document(_materialize(storage, ver, art.name, tmp)):
                blocks.append(type(b)(document=art.name, locator=b.locator, text=b.text))
            state = pictures.status(db, storage, art, ver)
            blocks += pictures.blocks(db, art, state)
            unread += len(pictures.unread(state))
            names.append(f"{art.name} v{ver.version}")
        except Exception as exc:  # unreadable document: skip it, note it
            log.warning("could not read %s v%s: %s", art.name, ver.version, type(exc).__name__)
    return blocks, names, unread


def analyze(db: Session, storage, actor: svc.Actor, project: Project, art: Artifact, ver: ArtifactVersion, did: str = "uploaded") -> None:
    ext = _ext(art.name)
    if ext not in SHEET_EXT | DOC_EXT:
        ver.analysis_status = "skipped"
        return
    with tempfile.TemporaryDirectory(prefix="relay-") as d:
        tmp = Path(d)
        if ext in SHEET_EXT:
            prev = _version(db, art, ver.version - 1)
            if prev is None:
                extract_workbook(_materialize(storage, ver, art.name, tmp))  # say so now if it can't be read
                ver.analysis_status, ver.analysis = "done", {"summary": "First version; nothing to compare yet."}
                return
            old = extract_workbook(_materialize(storage, prev, art.name, tmp))
            new = extract_workbook(_materialize(storage, ver, art.name, tmp))
            moves = find_moves(old, new)
            changes = diff_workbooks(old, new, moves)
            if moves.any:  # what people confirmed about a cell goes with it to its new place
                for link in db.scalars(select(NumberLink).where(NumberLink.model_id == art.id)).all():
                    link.cell = moves.locator(link.cell) or link.cell
            blocks, doc_names, unread = _current_documents(db, project, storage, tmp)
            stale = find_stale_references(_earlier_values(db, storage, art, ver, new, tmp), new, blocks)
            unrecalc = [c for c in changes if c.kind == "possibly_stale" or "cache_missing" in c.flags]
            summary = f"v{ver.version} vs v{prev.version}: {_n(len(changes), 'cell change')}; {_stale_summary(stale, unread)}"
            if unrecalc:
                summary += f"; {_n(len(unrecalc), 'formula result')} may not be recalculated"
            ver.analysis = {
                "summary": summary,
                "compared_to_version": prev.version,
                "documents_checked": doc_names,
                "changes": [asdict(c) | _shown_as(c, new, old) for c in changes[:MAX_STORED_CHANGES]],
                "changes_truncated": len(changes) > MAX_STORED_CHANGES,
                "moved": moves.runs(),  # so a cell's history can be followed past an inserted row
                "stale_references": [asdict(s) for s in stale],
                "warnings": old.warnings + new.warnings,
            }
            ver.analysis_status = "done"
            older = _model_checks(db, project, str(art.id))
            item = None
            if stale:
                item = _open_item(
                    db, project, actor, _describe(stale, f"{art.name} v{ver.version}"),
                    f"Found automatically when {actor.user.display_name} {did} {art.name} v{ver.version}.",
                    {"artifact_id": str(art.id), "version": ver.version, "check": "stale_references"},
                )
            if older:
                db.flush()
                _supersede(db, project, actor, older, item, f"{art.name} v{ver.version} checked: nothing left to update")
        else:
            # A document: compare it with the latest change of every spreadsheet in the project.
            blocks = [type(b)(document=art.name, locator=b.locator, text=b.text) for b in extract_document(_materialize(storage, ver, art.name, tmp))]
            state = pictures.status(db, storage, art, ver)
            blocks += pictures.blocks(db, art, state)
            _tick_fixed(db, project, actor, art, ver, blocks, pictures.unread(state))
            stale_all, checked = _against_models(db, project, storage, blocks, tmp)
            found_all = [s for _, _, f in stale_all for s in f]
            ver.analysis = {
                "summary": (f"Checked against {', '.join(checked)}: {_stale_summary(found_all, len(pictures.unread(state)))}" if checked else None),
                "checked_against": checked,
                "stale_references": [asdict(s) for s in found_all],
            }
            ver.analysis_status = "done"
            _list_places(db, project, actor, art, ver, stale_all, f"Found automatically when {actor.user.display_name} {did} {art.name} v{ver.version}.")


def _against_models(db: Session, project: Project, storage, blocks: list, tmp: Path) -> tuple[list, list[str]]:
    """Old numbers in these blocks, from the latest change of every spreadsheet in the project."""
    stale_all, checked = [], []
    for sheet in svc.live(db, project):
        if _ext(sheet.name) not in SHEET_EXT or sheet.current_version < 2:
            continue
        cur = _version(db, sheet, sheet.current_version)
        try:
            new = extract_workbook(_materialize(storage, cur, sheet.name, tmp))
        except Exception as exc:
            log.warning("could not read %s: %s", sheet.name, type(exc).__name__)
            continue
        found = find_stale_references(_earlier_values(db, storage, sheet, cur, new, tmp), new, blocks)
        checked.append(f"{sheet.name} v{cur.version}")
        if found:
            stale_all.append((sheet, cur, found))
    return stale_all, checked


def _list_places(db: Session, project: Project, actor: svc.Actor, art: Artifact, ver: ArtifactVersion, stale_all: list, reason: str, known=None, join: bool = False) -> None:
    """Open a checklist per spreadsheet for the places in a document that aren't on one yet.
    `known(sheet, place)`: leave out this one too. `join`: add to this version's open checklist, if
    it has one, so five pictures don't make five lists."""
    for sheet, cur, found in stale_all:
        listed = _listed_places(db, project, str(sheet.id))
        fresh = [f for f in found if svc.stale_key(asdict(f)) not in listed and not (known and known(sheet, f))]
        if not fresh:
            continue  # every place is already on an open checklist for this spreadsheet
        if join and _add_places(db, project, actor, art, ver, sheet, cur, fresh):
            continue
        _open_item(
            db, project, actor, _describe(fresh, f"{sheet.name} v{cur.version}"), reason,
            {"artifact_id": str(art.id), "version": ver.version, "check": "stale_references", "model_artifact_id": str(sheet.id),
             "keys": sorted({svc.stale_key(asdict(f)) for f in fresh})},
        )


def _add_places(db: Session, project: Project, actor: svc.Actor, art: Artifact, ver: ArtifactVersion, sheet: Artifact, cur: ArtifactVersion, fresh: list) -> bool:
    for it in _model_checks(db, project, str(sheet.id)):
        src = it.source or {}
        if (src.get("artifact_id"), src.get("version")) != (str(art.id), ver.version) or src.get("keys") is None:
            continue
        keys = {svc.stale_key(asdict(f)) for f in fresh}
        it.source = src | {"keys": sorted({*src["keys"], *keys})}
        it.text = _describe([SimpleNamespace(**r) for r in svc.stale_places(db, project, it)], f"{sheet.name} v{cur.version}")[:5000]
        it.item_revision += 1
        it.updated_at = svc.utcnow()
        n = len(keys)
        it.project_revision = svc._bump(db, project, svc.Actor(user=actor.user, via="system", token=actor.token), "open_item.checked", "log_item", it.id,
                                        f"{_n(n, 'more place')} to check on #{it.number}")
        db.add(LogItemHistory(project_id=project.id, item_id=it.id, item_revision=it.item_revision, status=it.status, text=it.text, changed_by=actor.user.id, note=f"added {n}"))
        db.flush()
        return True
    return False


def check_picture(db: Session, storage, actor: svc.Actor, project: Project, art: Artifact, ver: ArtifactVersion, picture, blocks: list, was: list) -> list:
    """Somebody's AI has just read a picture: check its numbers. The rest of the document was
    checked when it was saved, so places people ticked there stay ticked. `was`: the picture's
    earlier reading. What that already put on a list isn't listed again, ticked or not."""
    with batch(), tempfile.TemporaryDirectory(prefix="relay-") as d:
        stale_all, _ = _against_models(db, project, storage, blocks, Path(d))
    found = [s for _, _, f in stale_all for s in f]
    state = pictures.status(db, storage, art, ver)
    texts = {b.text for b in blocks}
    gone = {b.locator for b in was if b.text not in texts}
    _tick_fixed(db, project, actor, art, ver, pictures.blocks(db, art, state), pictures.unread(state), reread=gone)
    before = ver.analysis or {}
    kept = [r for r in before.get("stale_references") or [] if r.get("locator") not in gone]
    have = {svc.stale_key(r) for r in kept}
    summary = before.get("summary")
    if before.get("checked_against"):
        everything = {svc.stale_key(r): r for r in [*kept, *(asdict(s) for s in found)]}
        summary = f"Checked against {', '.join(before['checked_against'])}: {_stale_summary([SimpleNamespace(confidence=r.get('confidence')) for r in everything.values()], len(pictures.unread(state)))}"
    ver.analysis = before | {"summary": summary, "stale_references": kept + [asdict(s) for s in found if svc.stale_key(asdict(s)) not in have]}
    db.flush()
    earlier = {b.text for b in was}

    def known(sheet: Artifact, place) -> bool:
        return place.matched_text in earlier and place.matched_text in _ever_listed(db, project, str(sheet.id), art.name, picture)

    _list_places(db, project, actor, art, ver, stale_all, f"Found automatically when {actor.user.display_name}'s AI read a picture in {art.name} v{ver.version}.", known, join=True)
    return found


def old_numbers(db: Session, project: Project, storage, blocks: list) -> list:
    with batch(), tempfile.TemporaryDirectory(prefix="relay-") as d:
        return [s for _, _, f in _against_models(db, project, storage, blocks, Path(d))[0] for s in f]


def _ever_listed(db: Session, project: Project, sheet_id: str, document: str, picture) -> set[str]:
    """Old numbers from this picture that are, or were, on a checklist for a spreadsheet."""
    items = db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item")).all()
    return {
        p.get("matched_text") for it in items
        if (it.source or {}).get("check") and sheet_id in (it.source.get("artifact_id"), it.source.get("model_artifact_id"))
        for p in svc.stale_places(db, project, it) if p.get("document") == document and in_picture(p.get("locator", ""), picture.locator)
    }


def _ai_text(storage, art: Artifact, ver: ArtifactVersion) -> list[dict]:
    """Text in the file that seems aimed at an AI. Runs apart from the change check, so a file
    that check can't handle still gets looked at."""
    try:
        with tempfile.TemporaryDirectory(prefix="relay-") as d:
            return scan_file(_materialize(storage, ver, art.name, Path(d)))
    except Exception as exc:
        log.warning("could not scan %s v%s: %s", art.name, ver.version, type(exc).__name__)
        return []


def run_after_upload(storage):
    """Builds the hook the API and web upload handlers call, in the same transaction."""
    def hook(db: Session, actor: svc.Actor, project_id: Any, result: dict, did: str = "uploaded") -> dict:
        with batch():  # one reading process for this upload
            return check(db, actor, project_id, result, did)

    def check(db: Session, actor: svc.Actor, project_id: Any, result: dict, did: str = "uploaded") -> dict:
        project = db.get(Project, svc._uuid(project_id, "project"))
        art = db.get(Artifact, svc._uuid(result["artifact_id"], "file"))
        ver = _version(db, art, result["version"])
        try:
            with db.begin_nested():
                analyze(db, storage, actor, project, art, ver, did)
        except Exception as exc:
            ver.analysis_status = "failed"
            ver.analysis_error = f"{type(exc).__name__}: could not read this file's contents."
            log.warning("analysis failed for %s v%s: %s", art.name, ver.version, type(exc).__name__)
        found = _ai_text(storage, art, ver)
        if found:
            ver.analysis = (ver.analysis or {}) | {"ai_text": found}
        db.flush()
        return result | {"ai_text": found, "analysis_status": ver.analysis_status, "analysis_summary": (ver.analysis or {}).get("summary")}

    return hook
