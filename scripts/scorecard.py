"""Run Relay's scorecard and show each score next to the best so far and the target.

    uv run python scripts/scorecard.py          # run and show
    uv run python scripts/scorecard.py --save   # also make these scores the new baseline
                                                # and add a line to docs/scorecard/log.md

Every score is "lower is better". See docs/scorecard/README.md for what each one means.
Needs RELAY_TEST_DATABASE_URL, like the tests.
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BASELINE = REPO / "docs" / "scorecard" / "baseline.json"
LOG = REPO / "docs" / "scorecard" / "log.md"
LATEST = REPO / "var" / "scorecard" / "latest.json"

# (goal, plain description, target). Order is the order shown.
METRICS = {
    "w1_trips_out_of_chat": ("1 fewer tabs", "Trips to the Relay page in the catch-up-and-fix loop", 0),
    "w1_page_clicks": ("1 fewer tabs", "Clicks on the Relay page in that loop", 0),
    "w2_steps": ("1 fewer tabs", "Actions in the two-at-once loop", 5),
    "w1_told_twice": ("2 no dual input", "Times a person tells Relay what it already has", 0),
    "races_lost": ("3 no overwrites", "Races where work or intent is silently lost", 0),
    "races_unclear": ("3 no overwrites", "Races where the second person isn't told who changed what", 0),
    "page_jargon": ("4 plain words", "Words people don't need on the page", 0),
    "page_long_sentences": ("4 plain words", "Sentences over 30 words on the page", 0),
    "plain_message_gaps": ("4 plain words", "AI write tools with no plain message to pass on", 0),
    "catchup_missing": ("6 catch-up", "Facts the AI misses from one catch-up call", 0),
    "brief_chars_over_cap": ("6 catch-up", "Characters the brief runs over its cap on a big project", 0),
    "detect_missed": ("7 detection", "Old numbers not flagged", 0),
    "detect_false_alarms": ("7 detection", "Fine numbers flagged", 0),
    "detect_downgraded": ("7 detection", "Clear cases only marked 'check'", 0),
}


def main() -> int:
    save = "--save" in sys.argv
    LATEST.unlink(missing_ok=True)
    run = subprocess.run([sys.executable, "-m", "pytest", "apps/api/tests/scorecard", "-q", "-p", "no:cacheprovider"], cwd=REPO)
    if not LATEST.exists():
        print("No scores were written; see the test output above.")
        return 1
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    base = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}

    print(f"\n{'Goal':<16} {'Score':<58} {'Now':>5} {'Best':>5} {'Target':>6}")
    total_gap = 0
    for name, (goal, words, target) in METRICS.items():
        now = (latest.get(name) or {}).get("value")
        best = (base.get(name) or {}).get("value")
        mark = "" if now is None or best is None else (" better" if now < best else " WORSE" if now > best else "")
        print(f"{goal:<16} {words:<58} {'-' if now is None else now:>5} {'-' if best is None else best:>5} {target:>6}{mark}")
        if now is not None:
            total_gap += max(0, now - target)
    print(f"\nDistance from all targets: {total_gap} (lower is better).")

    if save:
        if run.returncode != 0:
            print("Not saving: some tests failed.")
            return 1
        BASELINE.write_text(json.dumps({k: {"value": v["value"]} for k, v in sorted(latest.items())}, indent=2) + "\n", encoding="utf-8")
        line = f"- {date.today().isoformat()}: distance {total_gap}. " + ", ".join(f"{k} {v['value']}" for k, v in sorted(latest.items()))
        LOG.write_text((LOG.read_text(encoding="utf-8") if LOG.exists() else "# Scorecard log\n\nNewest last. One line per saved baseline.\n\n") + line + "\n", encoding="utf-8")
        print(f"Saved the baseline and added a line to {LOG.relative_to(REPO)}.")
    return run.returncode


if __name__ == "__main__":
    sys.exit(main())
