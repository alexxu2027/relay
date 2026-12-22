"""Compare two versions of a workbook cell by cell. Formatting is ignored."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from openpyxl.utils.cell import column_index_from_string, get_column_letter

from .align import Moves, find_moves, moved
from .extract import Cell, WorkbookCells
from .numbers import same_number

MAX_RANGE_CELLS = 10_000

REF_RE = re.compile(
    r"(?:(?P<sheet>'[^']+'|[A-Za-z_][\w.]*)!)?"
    r"\$?(?P<c1>[A-Z]{1,3})\$?(?P<r1>\d+)"
    r"(?::\$?(?P<c2>[A-Z]{1,3})\$?(?P<r2>\d+))?"
)


@dataclass(frozen=True)
class CellChange:
    locator: str
    label: str
    kind: str  # value_changed | formula_changed | added | removed | possibly_stale
    old_value: Any = None
    new_value: Any = None
    old_formula: str | None = None
    new_formula: str | None = None
    flags: tuple[str, ...] = field(default_factory=tuple)


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return same_number(float(a), float(b))
    return a == b


def formula_refs(formula: str, own_sheet: str) -> set[str]:
    """Cell locators a formula refers to. Ranges are expanded up to a limit."""
    refs: set[str] = set()
    body = re.sub(r'"[^"]*"', "", formula)  # drop string literals
    for m in REF_RE.finditer(body):
        sheet = (m.group("sheet") or own_sheet).strip("'")
        c1, r1 = m.group("c1"), int(m.group("r1"))
        if m.group("c2"):
            c2, r2 = m.group("c2"), int(m.group("r2"))
            ci1, ci2 = sorted((column_index_from_string(c1), column_index_from_string(c2)))
            ra, rb = sorted((r1, r2))
            if (ci2 - ci1 + 1) * (rb - ra + 1) > MAX_RANGE_CELLS:
                continue
            for ci in range(ci1, ci2 + 1):
                for r in range(ra, rb + 1):
                    refs.add(f"{sheet}!{get_column_letter(ci)}{r}")
        else:
            refs.add(f"{sheet}!{c1}{r1}")
    return refs


def _same_formula(a: str | None, b: str | None) -> bool:
    """Excel drops or adds the quotes around a sheet's name when the sheet is renamed."""
    if a == b or a is None or b is None:
        return a == b
    return re.sub(r"'((?:[^']|'')+)'!", r"\1!", a) == re.sub(r"'((?:[^']|'')+)'!", r"\1!", b)


def _flags(cell: Cell | None) -> tuple[str, ...]:
    return ("cache_missing",) if cell is not None and cell.cache_missing else ()


def diff_workbooks(old: WorkbookCells, new: WorkbookCells, moves: Moves | None = None) -> list[CellChange]:
    """Changes by their address in the new version. Rows, columns and sheets that only moved
    aren't changes (align.py)."""
    changes: dict[str, CellChange] = {}
    was, gone = moved(old, moves or find_moves(old, new))
    for c in gone:
        # Another cell may have this address now; say which version the address is from.
        loc = c.locator if c.locator not in new.cells and c.locator not in was else f"{c.locator} (older version)"
        changes[loc] = CellChange(loc, c.label, "removed", old_value=c.value, old_formula=c.formula)
    for loc in was.keys() | new.cells.keys():
        a, b = was.get(loc), new.cells.get(loc)
        if a is None and b is not None:
            changes[loc] = CellChange(loc, b.label, "added", new_value=b.value, new_formula=b.formula, flags=_flags(b))
        elif b is None and a is not None:
            changes[loc] = CellChange(loc, a.label, "removed", old_value=a.value, old_formula=a.formula)
        elif a is not None and b is not None:
            if not _same_formula(a.formula, b.formula):
                changes[loc] = CellChange(
                    loc, b.label or a.label, "formula_changed", a.value, b.value, a.formula, b.formula, _flags(b)
                )
            elif not _equal(a.value, b.value):
                changes[loc] = CellChange(
                    loc, b.label or a.label, "value_changed", a.value, b.value, a.formula, b.formula, _flags(b)
                )

    # Formula cells whose inputs changed but whose saved result did not: the file was
    # probably saved without recalculating. Propagate through chains of formulas.
    # Excel recalculates everything at once, so one new result from a formula nobody touched shows
    # the file was recalculated. The rest then simply didn't depend on it, like an unused scenario.
    recalculated = any(ch.kind == "value_changed" and ch.new_formula and "cache_missing" not in ch.flags for ch in changes.values())
    dirty = set() if recalculated else set(changes)
    refs_cache = {
        loc: formula_refs(c.formula, loc.split("!", 1)[0])
        for loc, c in new.cells.items()
        if c.formula
    }
    grew = True
    while grew:
        grew = False
        for loc, refs in refs_cache.items():
            if loc in dirty:
                continue
            if refs & dirty:
                c = new.cells[loc]
                changes[loc] = CellChange(
                    loc,
                    c.label,
                    "possibly_stale",
                    old_value=was[loc].value if loc in was else None,
                    new_value=c.value,
                    old_formula=c.formula,
                    new_formula=c.formula,
                    flags=("inputs_changed_but_saved_result_did_not",) + _flags(c),
                )
                dirty.add(loc)
                grew = True

    # Formula cells that changed but have no saved result at all.
    for loc, c in new.cells.items():
        if c.cache_missing and loc in changes and "cache_missing" not in changes[loc].flags:
            ch = changes[loc]
            changes[loc] = CellChange(**{**ch.__dict__, "flags": ch.flags + ("cache_missing",)})

    def sort_key(loc: str) -> tuple[str, int, int]:
        sheet, coord = loc.split("!", 1)
        m = re.match(r"([A-Z]+)(\d+)", coord)
        return (sheet, int(m.group(2)), column_index_from_string(m.group(1))) if m else (sheet, 0, 0)

    return [changes[k] for k in sorted(changes, key=sort_key)]
