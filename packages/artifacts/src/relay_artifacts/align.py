"""Find where each cell of an older workbook ended up in a newer one.

People insert and delete rows all the time, which moves everything below. Comparing C7 with C7
then reports dozens of changes that never happened and hides the one that did. So rows are
matched by their label, columns by their heading and sheets by their name first.

It only moves things when that explains the new file better: each sheet keeps the plain
address-by-address comparison unless more cells agree after moving.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Any

from openpyxl.utils.cell import column_index_from_string, get_column_letter

from .extract import Cell, WorkbookCells

MAX_PAIRS = 2_000_000  # pairs of rows with the same text; a list with one label 2,000 times has 4 million
ALIKE = 0.6

_AT = re.compile(r"^([A-Z]+)(\d+)$")
# A cell or range in a formula, with its $ signs. Not LOG10( and not part of a longer name.
_REF = re.compile(
    r"(?<![\w.$!'])(?P<sheet>(?:'(?:[^']|'')+'|[A-Za-z_][\w.]*)!)?"
    r"(?P<d1>\$?)(?P<c1>[A-Z]{1,3})(?P<e1>\$?)(?P<r1>\d+)"
    r"(?::(?P<d2>\$?)(?P<c2>[A-Z]{1,3})(?P<e2>\$?)(?P<r2>\d+))?(?![\w(!.])"
)
Grid = dict[tuple[int, int], Cell]  # (row, column): cell


def _split(locator: str) -> tuple[str, int, int] | None:
    sheet, _, at = locator.rpartition("!")
    m = _AT.match(at)
    return (sheet, int(m[2]), column_index_from_string(m[1])) if m else None


def _join(sheet: str, row: int, col: int) -> str:
    return f"{sheet}!{get_column_letter(col)}{row}"


def _grids(wb: WorkbookCells) -> dict[str, Grid]:
    out: dict[str, Grid] = defaultdict(dict)
    for loc, c in wb.cells.items():
        at = _split(loc)
        if at is not None:
            out[at[0]][at[1], at[2]] = c
    return out


@dataclass
class Lines:
    """Old row (or column) numbers to new ones. Empty means nothing moved."""

    to: dict[int, int] = field(default_factory=dict)
    gone: set[int] = field(default_factory=set)
    known: dict[tuple[int, int], int] = field(default_factory=dict)

    def new(self, n: int, end: int = 0) -> int | None:
        """Where line n is now, or None if it's gone. For the end of a range, `end` says which
        way to look for the nearest line that's still there (1 down, -1 up). Empty lines have no
        label to match; they keep their distance from the line above."""
        if not self.to or n in self.to:
            return self.to.get(n, n)
        if n in self.gone and not end:
            return None
        if (n, end) not in self.known:
            self.known[n, end] = self._nearest(n, end or -1)
        return self.known[n, end]

    def _nearest(self, n: int, step: int) -> int:
        near = [o for o in self.to if (o > n if step > 0 else o < n)]
        if not near:
            return n
        o = min(near) if step > 0 else max(near)
        return self.to[o] if n in self.gone else self.to[o] + (n - o)


@dataclass
class Moves:
    sheets: dict[str, str]  # old name: new name
    rows: dict[str, Lines]  # by old sheet name
    cols: dict[str, Lines]

    @property
    def any(self) -> bool:
        return any(a != b for a, b in self.sheets.items()) or any(x.to for x in (*self.rows.values(), *self.cols.values()))

    def locator(self, old: str) -> str | None:
        at = _split(old)
        if at is None or at[0] not in self.sheets:
            return None
        row, col = self.rows[at[0]].new(at[1]), self.cols[at[0]].new(at[2])
        return None if row is None or col is None else _join(self.sheets[at[0]], row, col)

    def formula(self, text: str | None, own: str) -> str | None:
        """An old formula the way Excel would have rewritten it after the move."""
        if text is None or not self.any:
            return text

        def ref(m: re.Match) -> str:
            name = (m["sheet"] or "")[:-1]
            sheet = name[1:-1].replace("''", "'") if name.startswith("'") else name or own
            if sheet not in self.sheets:
                return m[0]
            rows, cols = self.rows[sheet], self.cols[sheet]
            is_range = m["c2"] is not None
            ends = [(rows.new(int(m["r1"]), 1 if is_range else 0), cols.new(column_index_from_string(m["c1"]), 1 if is_range else 0))]
            if is_range:
                ends.append((rows.new(int(m["r2"]), -1), cols.new(column_index_from_string(m["c2"]), -1)))
            if any(r is None or c is None or r < 1 or c < 1 for r, c in ends):
                return "#REF!"
            new = self.sheets[sheet]
            out = "" if not name else (new if re.fullmatch(r"[A-Za-z_][\w.]*", new) and not name.startswith("'") else "'" + new.replace("'", "''") + "'") + "!"
            out += f"{m['d1']}{get_column_letter(ends[0][1])}{m['e1']}{ends[0][0]}"
            return out + (f":{m['d2']}{get_column_letter(ends[1][1])}{m['e2']}{ends[1][0]}" if is_range else "")

        parts = text.split('"')  # every second part is text in quotes
        return '"'.join(p if i % 2 else _REF.sub(ref, p) for i, p in enumerate(parts))

    def runs(self) -> dict[str, Any]:
        """A small form to store: for each sheet, [first new line, last new line, first old line]."""
        def lines(x: Lines) -> list[list[int]]:
            out: list[list[int]] = []
            for o, n in sorted(x.to.items(), key=lambda p: p[1]):
                if out and out[-1][2] - out[-1][0] == o - n:
                    out[-1][1] = n
                else:
                    out.append([n, n, o])
            return out

        return {new: {"was": old, "rows": lines(self.rows[old]), "cols": lines(self.cols[old])} for old, new in self.sheets.items()
                if old != new or self.rows[old].to or self.cols[old].to}


def before(runs: dict[str, Any] | None, locator: str) -> str | None:
    """The address a cell had in the older version, from stored `runs`. None: it wasn't there."""
    at = _split(locator)
    sheet = (runs or {}).get(at[0]) if at else None
    if at is None or sheet is None:
        return locator

    def line(n: int, table: list[list[int]]) -> int | None:
        if not table:
            return n
        return next((o + n - a for a, b, o in table if a <= n <= b), None)

    row, col = line(at[1], sheet["rows"]), line(at[2], sheet["cols"])
    return None if row is None or col is None else _join(sheet["was"], row, col)


# ---------------------------------------------------------------- matching


def _word(v: Any) -> str:
    return " ".join(v.split()).casefold() if isinstance(v, str) else ""


def _row_names(g: Grid) -> dict[int, tuple[str, str]]:
    """For each row its label, and all its text. Lists often repeat a label on every row, and a
    note next to a label often changes, so both are needed."""
    text: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for (r, c), cell in g.items():
        word = "" if cell.formula else _word(cell.value)
        text[r] += [(c, word)] if word else []
    return {r: (min(text[r])[1], " | ".join(w for _, w in sorted(text[r]))) if text[r] else ("", "") for r in sorted(text)}


def _col_names(g: Grid) -> dict[int, tuple[str, str]]:
    seen: dict[int, Counter] = defaultdict(Counter)
    for (_, c), cell in g.items():
        seen[c][_word(cell.header)] += 1
    top = {c: seen[c].most_common(1)[0][0] for c in sorted(seen)}
    return {c: (name, name) for c, name in top.items()}


def _match(old: dict[int, tuple[str, str]], new: dict[int, tuple[str, str]], same_numbers) -> Lines:
    if list(old.items()) == list(new.items()):
        return Lines()
    a, b = list(old), list(new)
    label_a, label_b = [v[0] for v in old.values()], [v[0] for v in new.values()]
    text_a, text_b = [v[1] for v in old.values()], [v[1] for v in new.values()]
    start, short = 0, min(len(a), len(b))
    while start < short and text_a[start] == text_b[start]:
        start += 1
    end = 0
    while end < short - start and text_a[-1 - end] == text_b[-1 - end]:
        end += 1
    for x, y in ((text_a, text_b), (label_a, label_b)):
        times = Counter(y[start : len(b) - end])
        if sum(times[v] for v in x[start : len(a) - end]) > MAX_PAIRS:
            return Lines()  # would take too long; compare address by address
    pairs = [(i, i) for i in range(start)] + [(len(a) - 1 - i, len(b) - 1 - i) for i in range(end)]

    def between(x: list[str], y: list[str], i1: int, i2: int, j1: int, j2: int, then) -> None:
        for op, k1, k2, m1, m2 in SequenceMatcher(None, x[i1:i2], y[j1:j2], autojunk=False).get_opcodes():
            if op == "equal" or (op == "replace" and k2 - k1 == m2 - m1):  # the same count: rewritten in place
                pairs.extend(zip(range(i1 + k1, i1 + k2), range(j1 + m1, j1 + m2), strict=True))
            elif op == "replace":
                then(i1 + k1, i1 + k2, j1 + m1, j1 + m2)

    def alike(i1: int, i2: int, j1: int, j2: int) -> None:
        at = j1
        for i in range(i1, i2):
            hit = next((k for k in range(at, j2) if same_numbers(a[i], b[k])
                        or (label_a[i] and label_b[k] and SequenceMatcher(None, label_a[i], label_b[k]).ratio() >= ALIKE)), None)
            if hit is not None:
                pairs.append((i, hit))
                at = hit + 1

    between(text_a, text_b, start, len(a) - end, start, len(b) - end, lambda *part: between(label_a, label_b, *part, alike))
    to = {a[i]: b[j] for i, j in pairs}
    return Lines(to, set(a) - set(to))


def _numbers(g: Grid) -> dict[int, list]:
    out: dict[int, list] = defaultdict(list)
    for (r, _), c in sorted(g.items()):
        if isinstance(c.value, (int, float)) and not isinstance(c.value, bool):
            out[r].append(c.value)
    return out


def _agree(a: Grid, b: Grid, rows: Lines, cols: Lines) -> int:
    n = 0
    for (r, c), cell in a.items():
        r2, c2 = rows.new(r), cols.new(c)
        other = b.get((r2, c2)) if r2 is not None and c2 is not None else None
        n += other is not None and other.value == cell.value and other.label == cell.label
    return n


def find_moves(old: WorkbookCells, new: WorkbookCells) -> Moves:
    a, b = _grids(old), _grids(new)
    sheets = {s: s for s in a if s in b}
    held = {s: Counter((c.label, repr(c.value)) for c in g.values()) for s, g in (*a.items(), *b.items()) if (s in a) != (s in b)}
    for s in sorted(a.keys() - b.keys()):  # renamed: most of what it held is now under a name that's new
        best = max((((held[s] & held[t]).total(), t) for t in sorted(b.keys() - a.keys() - set(sheets.values()))), default=(0, ""))
        if best[0] * 2 > len(a[s]):
            sheets[s] = best[1]
    moves = Moves(sheets, {}, {})
    for s, t in sheets.items():
        g, h = a[s], b[t]
        na, nb = _numbers(g), _numbers(h)
        rows = _match(_row_names(g), _row_names(h), lambda i, j, na=na, nb=nb: len(na.get(i, ())) > 1 and na[i] == nb.get(j))
        cols = _match(_col_names(g), _col_names(h), lambda i, j: False)
        none = Lines()
        options = [(none, none)] + [o for o in ((rows, none), (none, cols), (rows, cols)) if o[0].to or o[1].to]
        # max keeps the first of equals, so nothing is moved without a reason
        moves.rows[s], moves.cols[s] = max(options, key=lambda o: _agree(g, h, *o)) if len(options) > 1 else options[0]
    return moves


def moved(old: WorkbookCells, moves: Moves) -> tuple[dict[str, Cell], list[Cell]]:
    """The old cells under their new addresses, and the ones whose row, column or sheet is gone."""
    if not moves.any:
        return old.cells, []
    here, gone = {}, []
    for loc, c in old.cells.items():
        new = moves.locator(loc)
        if new is None:
            gone.append(c)
        else:
            here[new] = replace(c, locator=new, formula=moves.formula(c.formula, loc.rpartition("!")[0]))
    return here, gone
