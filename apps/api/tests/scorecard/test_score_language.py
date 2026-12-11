"""Scorecard goal 4: plain words for people, detail for the AI.

A balance, not zero jargon: technical words that help a person find or check something stay
(v2, slide 2 speaker notes, Assumptions!C5, EBITDA). What we count are words a person never
needs: internal ids, code names, raw data, and very long sentences. The AI's own brief (shown
in Setup for copying) is the AI layer and is not counted.
"""

import re

from scoring import score  # noqa: F401 (pytest fixture)
from harness import Steps, b64, set_cells, sphere, visible_text

# Each pattern: (why a person doesn't need it, regex). Edit freely; the answer key is ours.
JARGON = [
    ("internal id", r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"),
    ("checksum or hex code", r"\b[0-9a-f]{16,}\b"),
    ("machine timestamp", r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}"),
    ("code name with underscores", r"\b[a-z]+_[a-z_]+\b"),
    ("internal word 'artifact'", r"\bartifacts?\b"),
    ("internal word 'log item'", r"\blog items?\b"),
    ("internal revision counter", r"\brevision \d+|\br\d+\b"),
    ("internal word", r"\b(idempotency|locator|payload|enum|schema)\b"),
    ("raw value", r"\b(None|null|True|False|undefined|NaN)\b"),
    ("raw data", r"[\[{]\s*['\"]"),
    ("clumsy plural", r"\w\(s\)"),
]
LONG_WORDS = 30
WRITE_TOOLS = ("save_file", "publish_finding", "claim_editing")


def _jargon(text: str) -> list[str]:
    hits = []
    for why, pat in JARGON:
        for m in re.finditer(pat, text, re.I if why.startswith("internal word") else 0):
            line = text[max(0, text.rfind("\n", 0, m.start()) + 1): text.find("\n", m.end()) if "\n" in text[m.end():] else len(text)]
            hits.append(f"{why}: {m.group(0)!r} in {line.strip()[:120]!r}")
    return hits


def _long_sentences(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        for s in re.split(r"(?<=[.!?])\s+", line):
            if len(s.split()) > LONG_WORDS:
                out.append(s[:160])
    return out


def _busy_project(app, server, tmp_path):
    """A project mid-flow: Bob's AI saved a new model, the checklist is open, Alice's AI drafted
    a decision, Bob is editing the deck, and there is a note."""
    w = sphere(app, server, tmp_path, Steps())
    w.alice.chat("publish_finding", {"project_id": w.pid, "text": "Use a 15x multiple.", "reason": "Peers trade at 14-16x.",
                                     "idempotency_key": "l1", "kind": "decision"})
    draft = w.alice.chat("get_project_context", {"project_id": w.pid, "include_drafts": True})["items"][-1]
    edit = set_cells(w.files.model_v2.read_bytes(), {"Assumptions!C8": 14})
    saved = w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1,
                                     "reason": "Q3 guidance cut, and 14x because peers were re-rated.",
                                     "content_base64": b64(edit), "replaces": [draft["number"]]})
    claim = w.bob.chat("claim_editing", {"project_id": w.pid, "file": "Deck.pptx"})
    w.alice.visit(w.pid)
    w.alice.click(f"/p/{w.pid}/post", {"text": "Keeping FY2028 at $420m on purpose."})
    published = w.alice.chat("publish_finding", {"project_id": w.pid, "text": "Deck slide 5 needs a year.", "reason": "It says $420m with no year.",
                                                 "idempotency_key": "l2"})
    return w, {"save_file": saved, "claim_editing": claim, "publish_finding": published}


def test_language(app, server, tmp_path, score):
    w, results = _busy_project(app, server, tmp_path)
    pid = w.pid
    ctx = w.alice.chat("get_project_context", {"project_id": pid})
    model = next(f for f in ctx["files"] if f["name"] == "Model.xlsx")["artifact_id"]
    pages = {
        "session": f"/p/{pid}",
        "log": f"/p/{pid}?view=log",
        "setup": f"/p/{pid}?view=setup",
        "file changes": f"/p/{pid}?file={model}&tab=changes",
        "file out of date": f"/p/{pid}?file={model}&tab=stale",
        "file versions": f"/p/{pid}?file={model}&tab=versions",
    }
    jargon, long = [], []
    for name, url in pages.items():
        page = w.alice.web.get(url).text
        page = re.sub(r'<textarea id="brief".*?</textarea>', " ", page, flags=re.S)  # the AI layer, shown for copying
        text = visible_text(page)
        jargon += [h for h in _jargon(text) if h not in jargon]  # the same line on several views counts once
        long += [s for s in _long_sentences(text) if s not in long]

    gaps = []
    for tool in WRITE_TOOLS:
        msg = (results.get(tool) or {}).get("message")
        if not msg:
            gaps.append(f"{tool}: no plain message for the person")
        elif len(msg.split()) > 60 or _jargon(msg):
            gaps.append(f"{tool}: message too long or has jargon: {msg[:120]}")

    # The AI layer must keep its detail (so plain pages are not bought by thinning the brief).
    brief = ctx["brief_markdown"]
    assert "Model.xlsx v2" in brief and "#" in brief

    score("page_jargon", len(jargon), jargon)
    score("page_long_sentences", len(long), long)
    score("plain_message_gaps", len(gaps), gaps)
