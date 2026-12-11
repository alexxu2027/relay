"""Scorecard goal 6: clear catch-up messages and next steps.

Each scenario ends with Alice's AI making ONE call (get_project_context, default arguments).
The answer key lists the facts that call should give it. A fact is a set of patterns that must
all appear on one line of the brief; a "not:" fact must not appear. Missing facts are counted.
"""

import os
import re
from pathlib import Path

from scoring import score  # noqa: F401 (pytest fixture)
from harness import Steps, b64, current_bytes, replace_in_docx, replace_in_pptx, sphere

from relay_api import services as svc

REASON = "Updated the model for the Q3 guidance cut."
NEXT_STEP = r"\bnext\b|\bwhat to do\b|\bsuggested\b"
WAITING_ON_YOU = r"waiting on you|for you to|needs you|your (turn|call|ok)"
REPO_VAR = Path(__file__).resolve().parents[4] / "var" / "scorecard"
BRIEF_CAP = 8000  # characters; about two pages, so any AI reads all of it


def _facts(brief: str, key: dict) -> list[str]:
    lines = brief.splitlines()
    missing = []
    for name, pats in key.items():
        negate = name.startswith("not:")
        found = any(all(re.search(p, line, re.I) for p in pats) for line in lines)
        if found == negate:
            missing.append(name)
    return missing


def _bob_saves_model(w):
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1, "reason": REASON,
                             "content_base64": b64(w.files.model_v2.read_bytes())})


def scenario_model_changed(app, server, tmp_path):
    """Bob's AI saved a new model. Alice's AI comes in cold."""
    w = sphere(app, server, tmp_path / "s1", Steps())
    _bob_saves_model(w)
    brief = w.alice.chat("get_project_context", {"project_id": w.pid})["brief_markdown"]
    return brief, {
        "what changed: EBITDA 420 to 365": [r"FY2027 base EBITDA|Assumptions!C5", r"420", r"365"],
        "what changed: target 62 to 51": [r"target|Valuation!F20", r"62", r"51"],
        "who: Bob's AI saved v2": [r"Model\.xlsx v2", r"Bob"],
        "why: Bob's reason": [r"Q3 guidance cut"],
        "out of date: deck slide 1": [r"Deck\.pptx slide 1\b", r"\$420m"],
        "out of date: deck slide 2": [r"Deck\.pptx slide 2\b", r"\$62"],
        "out of date: write-up para 2": [r"Writeup\.docx para 2\b"],
        "waiting on you: agree with Model.xlsx v2": [WAITING_ON_YOU, r"Model\.xlsx v2"],
        "next step for you": [NEXT_STEP],
    }


def scenario_turn_taking(app, server, tmp_path):
    """Alice's AI looked earlier. Since then Bob's AI saved the model, fixed the deck and the
    write-up, Bob left a note, and Bob's AI drafted a decision."""
    w = sphere(app, server, tmp_path / "s2", Steps())
    w.alice.chat("get_project_context", {"project_id": w.pid})
    _bob_saves_model(w)
    deck = replace_in_pptx(current_bytes(app, w.pid, "Deck.pptx"), {"$420m": "$365m"}, only_slides={1})
    deck = replace_in_pptx(deck, {"$62": "$51"}, only_slides={2})
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Deck.pptx", "based_on_version": 1, "reason": "Deck uses the new EBITDA and target.", "content_base64": b64(deck)})
    doc = replace_in_docx(current_bytes(app, w.pid, "Writeup.docx"), {"$420,000,000": "$365,000,000"}, only_paras={2})
    doc = replace_in_docx(doc, {"$62": "$51"}, only_paras={3})
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Writeup.docx", "based_on_version": 1, "reason": "Write-up uses the new EBITDA and target.", "content_base64": b64(doc)})
    with app.state.transaction() as db:
        svc.add_log_item(db, w.bob.actor(db), w.pid, "note", "Kept FY2028 at $420m on purpose.")
    w.bob.chat("publish_finding", {"project_id": w.pid, "text": "Use a 15x multiple.", "reason": "Peers trade at 14-16x.", "idempotency_key": "c1", "kind": "decision"})
    brief = w.alice.chat("get_project_context", {"project_id": w.pid})["brief_markdown"]
    return brief, {
        "marks what is new since Alice's AI last looked": [r"since (you|your AI) last|new since"],
        "Bob's note": [r"Kept FY2028 at \$420m on purpose"],
        "Bob's draft decision": [r"Use a 15x multiple"],
        "deck fixed by Bob": [r"Deck\.pptx v2", r"Bob"],
        "not: still lists deck slide 1 as out of date": [r"Deck\.pptx slide 1\b", r"\$420m"],
        "not: still lists write-up para 2 as out of date": [r"Writeup\.docx para 2\b", r"420"],
        "waiting on you: Bob's saves and draft": [WAITING_ON_YOU],
        "next step for you": [NEXT_STEP],
    }


def scenario_overlap(app, server, tmp_path):
    """Working at the same time: Bob is editing the model, and Bob's AI saved a deck that says it
    replaces Alice's draft decision."""
    w = sphere(app, server, tmp_path / "s3", Steps())
    w.alice.chat("publish_finding", {"project_id": w.pid, "text": "Keep the $62 target on slide 2.", "reason": "The cut is not in consensus yet.",
                                     "idempotency_key": "c2", "kind": "decision"})
    draft = w.alice.chat("get_project_context", {"project_id": w.pid, "include_drafts": True})["items"][-1]
    w.bob.chat("claim_editing", {"project_id": w.pid, "file": "Model.xlsx"})
    deck = replace_in_pptx(current_bytes(app, w.pid, "Deck.pptx"), {"$62": "$51"}, only_slides={2})
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Deck.pptx", "based_on_version": 1, "reason": "Slide 2 shows the $51 target.",
                             "content_base64": b64(deck), "replaces": [draft["number"]]})
    brief = w.alice.chat("get_project_context", {"project_id": w.pid})["brief_markdown"]
    n = draft["number"]
    return brief, {
        "Bob is editing the model": [r"Model\.xlsx", r"edit", r"Bob"],
        "Deck v2 says it replaces Alice's draft": [r"Deck\.pptx v2", rf"replaces #{n}\b"],
        "names the draft being replaced": [r"Keep the \$62 target"],
        "waiting on you: agree or discuss Deck v2": [WAITING_ON_YOU, r"Deck\.pptx"],
        "next step for you": [NEXT_STEP],
    }


SCENARIOS = [scenario_model_changed, scenario_turn_taking, scenario_overlap]


def test_catch_up(app, server, tmp_path, score):
    missing = []
    for s in SCENARIOS:
        brief, key = s(app, server, tmp_path)
        if os.environ.get("SCORE_PEEK"):
            (REPO_VAR / f"peek-{s.__name__}.md").write_text(brief, encoding="utf-8")
        missing += [f"{s.__name__}: {m}" for m in _facts(brief, key)]
    score("catchup_missing", len(missing), missing)


def test_brief_stays_readable_on_a_big_project(app, server, tmp_path, score):
    """Months of work: 30 versions of a notes file, 60 notes, 12 drafts. The brief must stay short."""
    w = sphere(app, server, tmp_path / "big", Steps(), docs=False)
    with app.state.transaction() as db:
        a, b = w.alice.actor(db), w.bob.actor(db)
        for v in range(30):
            r = svc.upload_version(db, app.state.storage, a, w.pid, "Notes.md", f"# Notes\n\nRound {v}: numbers checked.\n".encode(), v, None, 10**6, f"Round {v} notes.")
            app.state.after_upload(db, a, w.pid, r)
        for i in range(60):
            svc.add_log_item(db, a if i % 2 else b, w.pid, "note", f"Note {i}: we talked about the comps set and kept it the same.")
        for i in range(12):
            svc.add_log_item(db, svc.Actor(user=b.user, via="connector", token=b.token), w.pid, "finding", f"Draft finding {i} about peer multiples.", "From the comps sheet.")
    brief = w.alice.chat("get_project_context", {"project_id": w.pid})["brief_markdown"]
    score("brief_chars_over_cap", max(0, len(brief) - BRIEF_CAP), [f"brief is {len(brief)} characters; cap {BRIEF_CAP}"])
