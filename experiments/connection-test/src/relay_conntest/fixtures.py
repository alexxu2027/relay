"""Invented project data for the connection test.

All figures are made up, following docs/spec/08_EVALUATION.md. They are not taken
from any real model, deck or write-up.
"""

from __future__ import annotations

PROJECT_ID = "demo-sphere-pitch"
PROJECT_NAME = "Demo: Sphere-style short pitch (synthetic data)"

MEMBERS = {
    "user-a": "User A",
    "user-b": "User B",
}

# Model versions: cell locator -> value. "formula" marks a cell whose cached value
# came from a formula; "cache_stale" marks a cached value that may be out of date.
MODEL_V1 = {
    "Assumptions!C5": {"label": "FY2027 base EBITDA ($m)", "value": 420},
    "Assumptions!C6": {"label": "FY2027 downside EBITDA ($m)", "value": 300},
    "Assumptions!C7": {"label": "Base EV/EBITDA multiple (x)", "value": 15.0},
    "Valuation!F20": {"label": "12-month target price ($)", "value": 62, "formula": True},
}

MODEL_V2 = {
    "Assumptions!C5": {"label": "FY2027 base EBITDA ($m)", "value": 365},
    "Assumptions!C6": {"label": "FY2027 downside EBITDA ($m)", "value": 300},
    "Assumptions!C7": {"label": "Base EV/EBITDA multiple (x)", "value": 15.0},
    "Valuation!F20": {
        "label": "12-month target price ($)",
        "value": 51,
        "formula": True,
        "cache_stale": True,
    },
}

DECK_V1 = {
    "slide 3, title": "Base case FY2027 EBITDA of $420m sits well below consensus",
    "slide 7, callout": "12-month target $62",
    "slide 9, table": "Downside EBITDA $300m",
}

WRITEUP_V1 = {
    "para 4": "We model FY2027 base EBITDA of $420m.",
    "para 11": "Our 12-month target is $62.",
}

ARTIFACTS = {
    "model": {
        "name": "Model.xlsx",
        "versions": {1: MODEL_V1, 2: MODEL_V2},
        "current": 2,
        "versions_meta": {
            1: {"author": "user-a", "revision": 1},
            2: {"author": "user-b", "revision": 4},
        },
    },
    "deck": {
        "name": "Deck.pptx",
        "versions": {1: DECK_V1},
        "current": 1,
        "versions_meta": {1: {"author": "user-a", "revision": 2}},
    },
    "writeup": {
        "name": "Writeup.docx",
        "versions": {1: WRITEUP_V1},
        "current": 1,
        "versions_meta": {1: {"author": "user-a", "revision": 2}},
    },
}

# Project log. status: accepted | draft | rejected | open
LOG = [
    {
        "id": "log-1",
        "kind": "decision",
        "status": "accepted",
        "text": "Valuation uses EV/EBITDA on FY2027 base EBITDA.",
        "author": "user-a",
        "reason": "Most comparable to peer set.",
        "revision": 1,
    },
    {
        "id": "log-2",
        "kind": "finding",
        "status": "rejected",
        "text": "New venue announcement is a near-term catalyst.",
        "author": "user-a",
        "reason": "Rejected: no dated announcement found.",
        "revision": 3,
    },
    {
        "id": "log-3",
        "kind": "decision",
        "status": "accepted",
        "text": "Cut FY2027 base EBITDA from $420m to $365m; target falls from $62 to $51.",
        "author": "user-b",
        "reason": "Lower utilization assumption after reviewing recent quarters.",
        "revision": 4,
        "evidence": {"artifact": "model", "version": 2, "locator": "Assumptions!C5"},
    },
    {
        "id": "log-4",
        "kind": "open_item",
        "status": "open",
        "text": "Deck slides 3 and 7 and write-up paras 4 and 11 still show $420m and $62.",
        "author": "user-b",
        "reason": "Model v2 changed these numbers.",
        "revision": 5,
    },
]

EVENTS = [
    {"revision": 1, "type": "artifact.version.published", "actor": "user-a", "ref": "model v1"},
    {"revision": 2, "type": "artifact.version.published", "actor": "user-a", "ref": "deck v1, writeup v1"},
    {"revision": 3, "type": "finding.rejected", "actor": "user-b", "ref": "log-2"},
    {"revision": 4, "type": "artifact.version.published", "actor": "user-b", "ref": "model v2 (log-3)"},
    {"revision": 5, "type": "open_item.created", "actor": "user-b", "ref": "log-4"},
]

STARTING_REVISION = 5
