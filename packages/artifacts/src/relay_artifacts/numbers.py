"""Find numbers in text and work out what a model cell's number means.

Kinds: "currency", "percent", "multiple", "plain". Values are normalized to base units,
so "$365m", "$365 million" and "$365,000,000" are all 365_000_000 currency.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache

_SUFFIX_SCALE = {
    "k": 1e3,
    "thousand": 1e3,
    "m": 1e6,
    "mm": 1e6,
    "mn": 1e6,
    "million": 1e6,
    "b": 1e9,
    "bn": 1e9,
    "billion": 1e9,
}

NUMBER_RE = re.compile(
    r"(?<![\w.])"
    r"(?:(?P<cur>\$)\s?\(?|\s?)"  # also "$(45)m"
    r"(?P<num>\d{1,3}(?:,\d{3})+|\d+|(?=\.\d))(?:\.(?P<dec>\d+))?"  # also "$.55"
    r"(?:\)?\s?(?P<suf>%|percent\b|per\scent\b|pct\b|x\b|turns\b|bn\b|billion\b|mm\b|mn\b|m\b|million\b|b\b|k\b|thousand\b))?",
    re.IGNORECASE,
)

# Parts of the text that hold digits but aren't amounts: dates, times, quarters, weights like 25/50/25.
_NOT_AMOUNTS = re.compile(
    r"\b\d{1,4}/\d{1,2}/\d{1,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}\b|\b[1-4]Q\s?'?\d{2,4}|\bQ[1-4]\b"
    r"|\b(?:jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec)[a-z]*\.?\s\d{1,2}(?:st|nd|rd|th)?\b(?![%,.]\d)",
    re.IGNORECASE,
)
QUARTER_RE = re.compile(r"\b(?P<q1>[1-4])Q\s?'?(?P<y1>\d{2,4})[AEP]?\b|\bQ(?P<q2>[1-4])\s?'?(?P<y2>\d{2,4})[AEP]?\b|\b(?P<y3>20\d{2})\s?Q(?P<q3>[1-4])\b", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(?:FY\s?'?(?P<fy>\d{2,4})|(?P<cy>20\d{2}))[AEP]?\b", re.IGNORECASE)


@dataclass(frozen=True)
class Mention:
    text: str
    start: int
    end: int
    value: float  # normalized to base units
    kind: str  # currency | percent | multiple | plain
    has_scale_word: bool  # "m", "million", "bn", ... or full digits with thousands separators


def find_numbers(text: str) -> list[Mention]:
    out: list[Mention] = []
    skip = [m.span() for m in _NOT_AMOUNTS.finditer(text)]
    for m in NUMBER_RE.finditer(text):
        if any(a <= m.start("num") < b for a, b in skip):
            continue
        raw = m.group("num")
        num = float(raw.replace(",", "") + ("." + m.group("dec") if m.group("dec") else ""))
        suf = (m.group("suf") or "").lower()
        if suf in ("%", "percent", "pct") or suf.startswith("per"):
            kind, value = "percent", num
        elif suf in ("x", "turns"):
            kind, value = "multiple", num
        else:
            value = num * _SUFFIX_SCALE.get(suf, 1.0)
            kind = "currency" if m.group("cur") else "plain"
        # Skip bare years like 2027 so they are not read as amounts.
        if kind == "plain" and not suf and 1900 <= num <= 2100 and not m.group("dec") and "," not in raw:
            continue
        out.append(
            Mention(
                text=re.sub(r"[()]", "", m.group(0)).strip(),
                start=m.start(),
                end=m.end(),
                value=value,
                kind=kind,
                has_scale_word=bool(suf) or "," in raw,
            )
        )
    return out


def rounds_to(mention: Mention, value: float) -> bool:
    """True when `value` written the way the mention is written gives the mention: 50.97 is "$51".
    One digit ("$5m") says too little to tell, so it never counts."""
    m = NUMBER_RE.search(mention.text)
    if m is None:
        return False
    dec = m.group("dec") or ""
    if len((m.group("num").replace(",", "") + dec).lstrip("0")) < 2:
        return False
    suf = (m.group("suf") or "").lower()
    step = _SUFFIX_SCALE.get(suf, 1.0) * 10 ** -len(dec)
    return abs(mention.value - value) <= step / 2 * (1 + 1e-9)


def years_in(text: str) -> set[int]:
    """The periods a text names: 2027 for a year, 20263 for the third quarter of 2026, so a
    quarter's number is never taken for the full year's."""
    years: set[int] = set()

    def quarter(m: re.Match) -> str:
        n = int(m["y1"] or m["y2"] or m["y3"])
        years.add((n + 2000 if n < 100 else n) * 10 + int(m["q1"] or m["q2"] or m["q3"]))
        return " "

    text = QUARTER_RE.sub(quarter, text)
    for m in YEAR_RE.finditer(text):
        y = m.group("fy") or m.group("cy")
        n = int(y)
        if n < 100:
            n += 2000
        years.add(n)
    return years


@dataclass(frozen=True)
class CellMeaning:
    kind: str  # currency | percent | multiple | plain
    scale: float  # multiply the cell value by this to get base units
    years: frozenset[int]


def meaning_from_label(label: str) -> CellMeaning:
    """Infer unit and scale from a row label such as 'FY2027 base EBITDA ($m)'."""
    low = label.lower()
    scale = 1.0
    kind = "plain"
    if re.search(r"\(\s*x\s*\)|multiple", low):
        kind = "multiple"
    elif "%" in low or "percent" in low or "margin" in low:
        kind = "percent"
    elif "$" in low or "usd" in low or "price" in low:
        kind = "currency"
    if kind in ("currency", "plain"):  # counts such as "Diluted shares (m)" carry a scale too
        if re.search(r"\$\s?(bn|b)\b|\(\s*\$?\s?bn\s*\)|in billions", low):
            scale = 1e9
        elif re.search(r"\$\s?(m|mm|mn)\b|\(\s*\$?\s?(m|mm|mn)\s*\)|in millions", low):
            scale = 1e6
        elif re.search(r"\$\s?k\b|\$\s?000\b|\(\s*\$?\s?k\s*\)|in thousands", low):
            scale = 1e3
    return CellMeaning(kind=kind, scale=scale, years=frozenset(years_in(label)))


# Rows that don't follow the sheet's "$ in millions": per-share amounts, prices, counts, days.
_OWN_UNIT = re.compile(r"\bper\b|/\s?(?:share|show|sh)\b|\beps\b|\bprice\b|#|\bcount\b|\bnumber\b|\bdays?\b|\byears?\b|\bmonths?\b|\(\$\)|\bfactor\b|\bbeta\b", re.IGNORECASE)


@lru_cache(maxsize=20_000)
def _meaning(label: str, header: str, shown_as: str, unit: float) -> CellMeaning:
    m = meaning_from_label(label)
    if m.kind == "plain" and m.scale == 1:  # comps tables: the row is a company, the column says what
        h = meaning_from_label(header)
        m = CellMeaning(h.kind, h.scale, m.years)
    if shown_as == "percent":  # Excel keeps 12% as 0.12
        m = CellMeaning("percent", 100.0, m.years)
    elif shown_as == "multiple":
        m = CellMeaning("multiple", 1.0, m.years)
    elif m.scale == 1 and m.kind in ("currency", "plain") and unit != 1 and not _OWN_UNIT.search(f"{label} | {header}"):
        m = CellMeaning(m.kind, unit, m.years)  # "$ in millions" at the top of the sheet
    return CellMeaning(m.kind, m.scale, m.years or frozenset(years_in(header)))


def meaning_of(cell) -> CellMeaning:
    """What a cell's number means, from its row label, column header and number format."""
    return _meaning(cell.label, cell.header, cell.shown_as, cell.unit)


_GENERIC = {"base", "total", "with", "from", "year", "case", "adjusted", "month", "actual", "estimate", "value", "live", "memo", "used"}


def label_words(label: str) -> set[str]:
    """The words that say what a row is about ("Diluted shares (m)" -> shares, diluted), used to
    tell "75 investors" apart from "75 diluted shares" when a number has no units."""
    words = {w for w in re.findall(r"[a-z]{4,}", label.lower()) if w not in _GENERIC}
    # Short names such as AOI, EPS or FCF say the most, so they count too.
    words |= {w.lower() for w in re.findall(r"\b[A-Z]{3}\b", label)} - {"usd", "yoy", "jan", "dec"}
    words = {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in words}  # "shares" also matches "share count"
    low = " ".join(label.lower().split())
    for names in _SAME_THING:
        if any(re.search(r"\b" + re.escape(n) + r"\b", low) for n in names):
            words |= set(names)
    return words


# Said in full in a model and in short in a deck, or the other way round.
_SAME_THING = (("free cash flow", "fcf"), ("earnings per share", "eps"), ("target price", "price target"), ("share price", "stock price"))
# On its own this says little: a target price and a ticket price are both a price.
_WEAK = {"price"}


def only_weakly(text: str, words: set[str]) -> bool:
    """The text shares nothing with the label but a word like "price", though the label says more."""
    return bool(words - _WEAK) and not mentions_topic(text, words - _WEAK)


def topic_score(text: str, words: set[str]) -> int:
    low = text.lower()
    return sum(1 for w in words if re.search(r"\b" + re.escape(w), low))


def mentions_topic(text: str, words: set[str]) -> bool:
    low = text.lower()
    return any(re.search(r"\b" + re.escape(w), low) for w in words)


def same_number(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
