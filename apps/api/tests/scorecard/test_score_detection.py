"""Scorecard goal 7: finding out-of-date numbers.

One model changes several numbers (v1 to v2). Each line of text below is one case with the
answer we expect: "definite" (clearly the old number: flag it), "review" (could be the old
number: ask a person), or None (fine: don't flag). The answer key is a judgment call and can be
edited; keep each case to one number so the result is unambiguous.
"""

from openpyxl import Workbook

from scoring import score  # noqa: F401 (pytest fixture)
from relay_artifacts import DocBlock, diff_workbooks, extract_workbook, find_stale_references

# (row, label, v1, v2). Unchanged rows are traps: the same number is still right there.
ROWS = [
    (5, "FY2027 base EBITDA ($m)", 420, 365),
    (6, "FY2027 downside EBITDA ($m)", 300, 300),
    (7, "FY2028 base EBITDA ($m)", 420, 420),
    (8, "Base EV/EBITDA multiple (x)", 15, 14),
    (9, "Net debt ($m)", 1650, 1700),
    (10, "Diluted shares (m)", 75, 78),
    (11, "12-month target price ($)", 62, 51),
    (12, "FY2027 EBITDA margin (%)", 18, 16),
]

CASES = [
    # Clearly the old number.
    ("FY2027 base EBITDA of $420m sits below consensus.", "definite"),
    ("FY2027 EBITDA of $420 million.", "definite"),
    ("FY2027 EBITDA of $420,000,000.", "definite"),
    ("FY2027 EBITDA of $0.42bn.", "definite"),
    ("FY2027 EBITDA of $420mm.", "definite"),
    ("FY2027 EBITDA of $420M.", "definite"),
    ("FY2027 EBITDA of US$420m.", "definite"),
    ("Our 12-month target is $62.", "definite"),
    ("12-month target of $62.00 per share.", "definite"),
    ("We value the company at 15x EV/EBITDA.", "definite"),
    ("A 15.0x multiple on FY2027.", "definite"),
    ("Net debt of $1,650m at year end.", "definite"),
    ("Net debt of $1.65bn at year end.", "definite"),
    ("75m diluted shares outstanding.", "definite"),
    ("An FY2027 EBITDA margin of 18%.", "definite"),
    # Could be the old number; a person should look.
    ("EBITDA could reach $420m.", "review"),  # no year, and FY2028 is still $420m
    ("Base EBITDA of 420.", "review"),  # no units
    # Fine as is.
    ("FY2028 base EBITDA of $420m.", None),
    ("Gross margin of 62% is in line with peers.", None),
    ("Downside EBITDA of $300m.", None),
    ("FY2026 EBITDA was $420m.", None),
    ("About $400m of EBITDA.", None),
    ("Our 12-month target is $51.", None),
    ("15 analysts cover the stock.", None),
    ("We met 75 investors on the roadshow.", None),
    # Added in round 5 after the fix, as cases it wasn't tuned on.
    ("FY2027 revenue of 420 is a coincidence.", None),
    ("We plan 420 new stores.", None),
    ("Shares: 75 million diluted.", "definite"),
    ("The share count is 75.", "review"),
    ("EBITDA guide of $420 million for FY2027 looks stale.", "definite"),
    ("Net debt is 1,650.", "review"),
    ("Margin expands to 18% by FY2029.", None),
]

RANK = {None: 0, "review": 1, "definite": 2}


def _model(path, col):
    wb = Workbook()
    a = wb.active
    a.title = "Assumptions"
    for row in ROWS:
        a[f"A{row[0]}"] = row[1]
        a[f"C{row[0]}"] = row[col]
    wb.save(path)
    return extract_workbook(path)


def test_detection(tmp_path, score):
    old, new = _model(tmp_path / "v1.xlsx", 2), _model(tmp_path / "v2.xlsx", 3)
    blocks = [DocBlock(document="Notes.md", locator=f"line {i}", text=t) for i, (t, _) in enumerate(CASES, 1)]
    found: dict[str, str] = {}
    for ref in find_stale_references(diff_workbooks(old, new), new, blocks):
        if RANK[ref.confidence] > RANK[found.get(ref.locator)]:
            found[ref.locator] = ref.confidence
    missed, false_alarms, downgraded = [], [], []
    for i, (text, want) in enumerate(CASES, 1):
        got = found.get(f"line {i}")
        if want and not got:
            missed.append(f"missed ({want}): {text}")
        elif got and not want:
            false_alarms.append(f"flagged as {got}: {text}")
        elif want == "definite" and got == "review":
            downgraded.append(f"only 'check': {text}")
    score("detect_missed", len(missed), missed)
    score("detect_false_alarms", len(false_alarms), false_alarms)
    score("detect_downgraded", len(downgraded), downgraded)
