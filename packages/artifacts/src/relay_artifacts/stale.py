"""Find places in documents that still quote a model number that has changed.

Confidence:
- "definite": the text quotes the old number with matching units and nothing else in
  the current model explains it.
- "review": plausible but uncertain (units unstated, or the same number is still current
  elsewhere in the model with no year in the text to tell them apart). A person decides.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .diff import CellChange
from .extract import DocBlock, WorkbookCells
from .numbers import CellMeaning, Mention, find_numbers, label_words, meaning_from_label, mentions_topic, same_number, years_in

SNIPPET = 70


@dataclass(frozen=True)
class StaleReference:
    document: str
    locator: str
    snippet: str
    matched_text: str
    cell: str
    label: str
    old_value: Any
    new_value: Any
    suggested: str
    confidence: str  # definite | review
    reason: str


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _kinds_compatible(mention: Mention, meaning: CellMeaning, on_topic: bool) -> bool:
    """on_topic: the text names what the cell is about (its label words). A bare number with no
    units only counts when it is on topic, so "75 investors" doesn't match "Diluted shares"."""
    if meaning.kind == "percent":
        return mention.kind == "percent"
    if meaning.kind == "multiple":
        return mention.kind == "multiple"
    if meaning.kind == "currency":
        return mention.kind == "currency" or (mention.kind == "plain" and (mention.has_scale_word or on_topic))
    return mention.kind in {"plain", "currency"} and (mention.has_scale_word or on_topic)


def _value_match(mention: Mention, value: float, meaning: CellMeaning) -> str | None:
    """'exact', 'unscaled' (same digits but units unstated), or None."""
    if same_number(mention.value, value * meaning.scale):
        return "exact"
    # Same digits with no units: "420", or "1,650" written out without "m".
    no_units = not mention.has_scale_word or not re.search(r"[a-z%]", mention.text, re.IGNORECASE)
    if meaning.scale != 1 and no_units and same_number(mention.value, value):
        return "unscaled"
    return None


def _format(value: float, meaning: CellMeaning) -> str:
    v = f"{value:,.2f}".rstrip("0").rstrip(".")
    if meaning.kind == "percent":
        return f"{v}%"
    if meaning.kind == "multiple":
        return f"{v}x"
    if meaning.kind == "currency":
        suffix = {1e9: "bn", 1e6: "m", 1e3: "k"}.get(meaning.scale, "")
        return f"${v}{suffix}"
    return v


def _snippet(text: str, start: int, end: int) -> str:
    a, b = max(0, start - SNIPPET), min(len(text), end + SNIPPET)
    return ("..." if a else "") + text[a:b] + ("..." if b < len(text) else "")


def find_stale_references(
    changes: list[CellChange],
    new_workbook: WorkbookCells,
    documents: list[DocBlock],
) -> list[StaleReference]:
    # Current numeric cells, to tell "old number" from "number still valid elsewhere".
    current = []
    for c in new_workbook.cells.values():
        n = _num(c.value)
        if n is not None and c.label:
            current.append((c, n, meaning_from_label(c.label)))

    found: list[StaleReference] = []
    seen: set[tuple[str, str, int]] = set()
    for ch in changes:
        if ch.kind not in {"value_changed", "formula_changed"}:
            continue
        old, new = _num(ch.old_value), _num(ch.new_value)
        if old is None or new is None or same_number(old, new) or not ch.label:
            continue
        meaning = meaning_from_label(ch.label)
        still_current = [
            (c, m)
            for c, n, m in current
            if c.locator != ch.locator and m.kind == meaning.kind and same_number(n * m.scale, old * meaning.scale)
        ]
        for block in documents:
            text_years = years_in(block.text)
            on_topic = mentions_topic(block.text, label_words(ch.label))
            for mention in find_numbers(block.text):
                if not _kinds_compatible(mention, meaning, on_topic):
                    continue
                how = _value_match(mention, old, meaning)
                if how is None:
                    continue
                if meaning.years and text_years and not (meaning.years & text_years):
                    continue  # the text is about a different period
                confidence, reason = "definite", f"Quotes the old value of {ch.locator}."
                if how == "unscaled":
                    confidence = "review"
                    reason = f"Same digits as the old value of {ch.locator}, but units are not stated."
                if still_current:
                    others_for_year = [c for c, m in still_current if text_years and (m.years & text_years)]
                    if others_for_year:
                        continue  # the text's year matches another cell that still has this value
                    if not (text_years and meaning.years & text_years):
                        confidence = "review"
                        names = ", ".join(c.locator for c, _ in still_current[:3])
                        reason = (
                            f"Matches the old value of {ch.locator}, but the same number is still "
                            f"current in {names}. No year in the text to tell them apart."
                        )
                key = (block.document, block.locator, mention.start)
                if key in seen:
                    continue
                seen.add(key)
                found.append(
                    StaleReference(
                        document=block.document,
                        locator=block.locator,
                        snippet=_snippet(block.text, mention.start, mention.end),
                        matched_text=mention.text,
                        cell=ch.locator,
                        label=ch.label,
                        old_value=ch.old_value,
                        new_value=ch.new_value,
                        suggested=_format(new, meaning),
                        confidence=confidence,
                        reason=reason,
                    )
                )
    return found
