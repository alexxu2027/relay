"""Scorecard plumbing: record each score, fail if it is worse than the baseline, and add it to
var/scorecard/latest.json. See docs/scorecard/README.md. Test modules import the `score`
fixture from here (not a conftest, so it can't clash with tests/conftest.py)."""

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
BASELINE = REPO / "docs" / "scorecard" / "baseline.json"
LATEST = REPO / "var" / "scorecard" / "latest.json"

# Every score is "lower is better" so the ratchet is one comparison.


def _baseline() -> dict:
    try:
        return json.loads(BASELINE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


@pytest.fixture
def score():
    """score(name, value, detail) records a score and fails if it got worse than the baseline."""
    base = _baseline()

    def record(name: str, value: float, detail=None):
        LATEST.parent.mkdir(parents=True, exist_ok=True)
        try:
            latest = json.loads(LATEST.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            latest = {}
        latest[name] = {"value": value, "detail": detail}
        LATEST.write_text(json.dumps(latest, indent=2, default=str), encoding="utf-8")
        best = (base.get(name) or {}).get("value")
        assert best is None or value <= best, (
            f"Scorecard: {name} got worse: {value} (best so far {best}). Detail: {detail}"
        )
        return value

    return record

