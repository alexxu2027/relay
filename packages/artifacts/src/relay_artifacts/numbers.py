"""Find numbers in text and work out what a model cell's number means.

Kinds: "currency", "percent", "multiple", "plain". Values are normalized to base units,
so "$365m", "$365 million" and "$365,000,000" are all 365_000_000 currency.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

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
    r"(?P<cur>\$)?\s?"
    r"(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d+))?"
    r"(?:\s?(?P<suf>%|x\b|bn\b|billion\b|mm\b|mn\b|m\b|million\b|b\b|k\b|thousand\b))?",
    re.IGNORECASE,
)

YEAR_RE = re.compile(r"\b(?:FY\s?'?(?P<fy>\d{2,4})|(?P<cy>20\d{2}))\b", re.IGNORECASE)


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
    for m in NUMBER_RE.finditer(text):
        raw = m.group("num")
        num = float(raw.replace(",", "") + ("." + m.group("dec") if m.group("dec") else ""))
        suf = (m.group("suf") or "").lower()
        if suf == "%":
            kind, value = "percent", num
        elif suf == "x":
            kind, value = "multiple", num
        else:
            value = num * _SUFFIX_SCALE.get(suf, 1.0)
            kind = "currency" if m.group("cur") else "plain"
        # Skip bare years like 2027 so they are not read as amounts.
        if kind == "plain" and not suf and 1900 <= num <= 2100 and not m.group("dec"):
            continue
        out.append(
            Mention(
                text=m.group(0).strip(),
                start=m.start(),
                end=m.end(),
                value=value,
                kind=kind,
                has_scale_word=bool(suf) or "," in raw,
            )
        )
    return out


def years_in(text: str) -> set[int]:
    years: set[int] = set()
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
        elif re.search(r"\$\s?k\b|\(\s*\$?\s?k\s*\)|in thousands", low):
            scale = 1e3
    return CellMeaning(kind=kind, scale=scale, years=frozenset(years_in(label)))


_GENERIC = {"base", "total", "with", "from", "year", "case", "adjusted", "month"}


def label_words(label: str) -> set[str]:
    """The words that say what a row is about ("Diluted shares (m)" -> shares, diluted), used to
    tell "75 investors" apart from "75 diluted shares" when a number has no units."""
    words = {w for w in re.findall(r"[a-z]{4,}", label.lower()) if w not in _GENERIC}
    return {w[:-1] if w.endswith("s") and len(w) > 4 else w for w in words}  # "shares" also matches "share count"


def mentions_topic(text: str, words: set[str]) -> bool:
    low = text.lower()
    return any(re.search(r"\b" + re.escape(w), low) for w in words)


def same_number(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
