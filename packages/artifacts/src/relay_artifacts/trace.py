"""Where did this number come from? Match each number in a document to model cells.

No AI: a number is matched by value, unit, year and the words around it. When more than one cell
fits, all of them are listed and a person decides; that choice can be passed back in as a link.

Status:
- "match": the number agrees with one cell (or the one a person confirmed)
- "old": it quotes a value the model no longer has
- "check": something fits, but a person should look
- "none": no cell in the models has this number
- "outside": a person said it doesn't come from a model
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field

from .extract import Cell, DocBlock, WorkbookCells, with_headings
from .numbers import QUARTER_RE, YEAR_RE, CellMeaning, Mention, find_numbers, label_words, meaning_of, rounds_to, topic_score, years_in
from .stale import StaleReference, _format, _kinds_compatible, _num, _snippet, _value_match

MAX_SOURCES = 8
MAX_NUMBERS = 2000

_SAME_AS = re.compile(r"^=\+?(?:(?:'(?P<q>(?:[^']|'')+)'|(?P<s>[A-Za-z_][\w.]*))!)?\$?(?P<c>[A-Z]{1,3})\$?(?P<r>\d+)$")


@dataclass(frozen=True)
class Source:
    model: str  # file name
    cell: str
    label: str
    header: str
    value: float
    shown: str  # the value written with its unit
    formula: str | None
    how: str  # exact | rounded | unscaled | differs


@dataclass
class TracedNumber:
    id: str  # this number in this version of the document
    key: str  # the same number in later versions, while the text around it stays the same
    locator: str
    text: str
    snippet: str
    status: str
    reason: str
    sources: list[Source] = field(default_factory=list)
    more_sources: int = 0
    suggested: str = ""
    confirmed: bool = False
    read_by: str = ""  # whose AI read it off a picture


@dataclass(frozen=True)
class Link:
    """A person's answer for one number: a cell, or None for "not from a model"."""

    model: str | None
    cell: str | None
    label: str = ""


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8", "replace")).hexdigest()


class _Index:
    """Numeric cells sorted by size, so each number is a quick lookup in a large model."""

    def __init__(self, books: dict[str, WorkbookCells]):
        rows = []
        for name, wb in books.items():
            for c in wb.cells.values():
                n = _num(c.value)
                if n is None or not (c.label or c.header):
                    continue
                m = meaning_of(c)
                rows.append((abs(n) * m.scale, name, c, n, m))
                if m.scale != 1:
                    rows.append((abs(n), name, c, n, m))  # for digits quoted without their unit
        rows.sort(key=lambda r: r[0])
        self.rows, self.sizes = rows, [r[0] for r in rows]

    def near(self, mention: Mention):
        slack = abs(mention.value) * 0.06 + 1e-9  # wider than two digits can round
        seen = set()
        for _, name, c, n, m in self.rows[bisect_left(self.sizes, mention.value - slack) : bisect_right(self.sizes, mention.value + slack)]:
            if (name, c.locator) not in seen:
                seen.add((name, c.locator))
                yield name, c, n, m


def _how(mention: Mention, n: float, m: CellMeaning, on_topic: bool) -> str | None:
    n = abs(n)  # documents write a loss of 45 as "$45m" or "($45m)"
    how = _value_match(mention, n, m)
    if how is None and rounds_to(mention, n * m.scale) and (on_topic or (mention.kind != "plain" and _digits(mention.text) >= 3)):
        return "rounded"
    if how is None and on_topic and m.scale != 1 and mention.kind == "plain" and rounds_to(mention, n):
        return "unscaled"  # "207" in a table, 206.95 in a model kept in millions
    return how


def _source(name: str, c: Cell, n: float, m: CellMeaning, how: str) -> Source:
    return Source(name, c.locator, c.label, c.header, n, _format(n, m), c.formula, how)


def _follow(cell: Cell, wb: WorkbookCells) -> str:
    """The cell a plain "=Sheet!B5" ends up at. A summary page that repeats an input is one source."""
    at = cell
    for _ in range(20):
        m = _SAME_AS.match(at.formula or "")
        if not m:
            break
        sheet = (m["q"] or "").replace("''", "'") or m["s"] or at.locator.rsplit("!", 1)[0]
        nxt = wb.cells.get(f"{sheet}!{m['c']}{m['r']}")
        if nxt is None:
            break
        at = nxt
    return at.locator


def _same_row(c: Cell) -> tuple:
    m = meaning_of(c)
    name = YEAR_RE.sub(" ", QUARTER_RE.sub(" ", re.sub(r"\([^)]*\)", " ", c.label)))
    return " ".join(re.findall(r"\w+", name.casefold())), m.kind, m.years


def _digits(text: str) -> int:
    return len(re.sub(r"\D", "", text).lstrip("0"))


def trace_numbers(
    blocks: list[DocBlock],
    books: dict[str, WorkbookCells],
    stale: dict[str, list[StaleReference]] | None = None,
    links: dict[str, Link] | None = None,
) -> list[TracedNumber]:
    links = links or {}
    index = _Index(books)
    old = {}
    for name, refs in (stale or {}).items():
        for r in refs:
            k = (r.locator, r.start)
            if k not in old or (old[k][1].confidence != "definite" and r.confidence == "definite"):
                old[k] = (name, r)
    explained = with_headings(blocks)
    out: list[TracedNumber] = []
    keys: dict[str, int] = {}
    for b in blocks:
        around = explained[b.locator]
        mentions = find_numbers(b.text)
        shape = " ".join(re.sub(r"\d[\d,.]*", "#", around).split()).casefold()
        if not re.search(r"[^\W\d_]{3}", shape):
            shape += "@" + b.locator  # nothing but a number: only its place tells it apart
        years = years_in(b.text) or years_in(around)
        for i, mention in enumerate(mentions):
            if len(out) >= MAX_NUMBERS:
                return out
            base = _hash(shape, str(i))
            keys[base] = keys.get(base, 0) + 1
            row = TracedNumber(
                id=_hash(b.locator, str(mention.start), mention.text)[:16],
                key=base if keys[base] == 1 else _hash(base, str(keys[base])),
                locator=b.locator, text=mention.text, snippet=_snippet(b.text, mention.start, mention.end), status="none", reason="",
            )
            if _decide(row, mention, around, years, index, books, old.get((b.locator, mention.start)), links.get(row.key)):
                if b.read_by:
                    row.read_by, row.snippet = b.read_by, _snippet(around, 0, len(b.text))  # a bare number says little
                    if row.status == "old":  # the reading itself could be wrong
                        row.status = "check"
                    if "Read from a picture" not in row.reason:
                        row.reason += f" Read from a picture by {b.read_by}."
                out.append(row)
    return out


def _decide(row, mention, around, years, index, books, stale, link) -> bool:
    """Fill in the row's answer. False when it isn't a number worth listing."""
    if link is not None and link.cell is None:
        row.status, row.reason, row.confirmed = "outside", "A person said this doesn't come from a model.", True
        return True
    if link is not None and link.model in books:
        c = books[link.model].cells.get(link.cell)
        n = _num(c.value) if c is not None else None
        if n is not None and c.label == link.label:
            m = meaning_of(c)
            how = _how(mention, n, m, True)
            row.sources, row.confirmed = [_source(link.model, c, n, m, how or "differs")], True
            if how:
                row.status, row.reason = "match", "Matches the cell a person confirmed."
            else:
                row.status, row.suggested = "old", _format(abs(n), m)
                row.reason = f"The cell a person confirmed now says {_format(n, m)}."
            return True
        moved = f"A person confirmed {link.cell} in {link.model}, but that cell has changed place or is empty. "
    else:
        moved = ""

    if mention.value == 0:
        return False  # "($000)" in a heading, or a zero, which any empty row would match
    # "3 reasons", "slide 2": a small bare number in a sentence isn't a claim to check.
    if not moved and stale is None and mention.kind == "plain" and not mention.has_scale_word and "." not in mention.text and mention.value < 100:
        if re.search(r"[^\W\d_]{3}", row.snippet):
            return False

    fits = []
    for name, c, n, m in index.near(mention):
        on_topic = topic_score(around, label_words(f"{c.label} {c.header}"))
        if not _kinds_compatible(mention, m, on_topic):
            continue
        how = _how(mention, n, m, on_topic)
        if how is None or (m.years and years and not (m.years & years)):
            continue
        fits.append((on_topic, how, bool(m.years & years), _source(name, c, n, m, how)))
    on_topic = max((f[0] for f in fits), default=0)
    for want in (lambda f: f[0] == on_topic, lambda f: f[1] == "exact", lambda f: f[2]):
        if any(want(f) for f in fits):
            fits = [f for f in fits if want(f)]
    ends: dict[tuple, Source] = {}
    for f in fits:  # a cell that only repeats another isn't a second source
        s = f[3]
        end = _follow(books[s.model].cells[s.cell], books[s.model])
        if (s.model, end) not in ends or s.cell == end:
            ends[(s.model, end)] = s
    found = list(ends.values())
    row.sources, row.more_sources = found[:MAX_SOURCES], max(0, len(found) - MAX_SOURCES)

    if stale is not None:
        name, r = stale
        row.suggested = r.suggested
        c = books[name].cells.get(r.cell)
        n = _num(c.value) if c is not None else None
        if n is not None and not any((s.model, s.cell) == (name, r.cell) for s in row.sources):
            row.sources = [_source(name, c, n, meaning_of(c), "differs"), *row.sources][:MAX_SOURCES]
        row.status, row.reason = ("old" if r.confidence == "definite" else "check"), moved + r.reason
        return True
    if not found:
        row.status, row.reason = ("check", moved + "No other cell has this number.") if moved else ("none", "No cell in the project's models has this number.")
        return True
    if moved:
        row.status, row.reason = "check", moved + "Confirm the right cell again."
    elif len(found) > 1 and on_topic and len({_same_row(books[s.model].cells[s.cell]) for s in found}) == 1:
        row.status, row.reason = "match", f"Matches {len(found)} cells with the same name and period."
    elif len(found) > 1:
        row.status, row.reason = "check", f"{len(found)} cells have this number. Pick the right one."
    elif (not on_topic and (_digits(mention.text) < 3 or found[0].how != "exact")) or (_digits(mention.text) < 2 and on_topic < 2):
        row.status, row.reason = "check", "One cell has this number, but the words around it don't say what it is."
    else:
        row.status = "match"
        row.reason = {"rounded": "Matches this cell, rounded.", "unscaled": "Same digits as this cell; the text doesn't give the unit."}.get(found[0].how, "Matches this cell.")
    return True


__all__ = ["Link", "Source", "TracedNumber", "trace_numbers"]
