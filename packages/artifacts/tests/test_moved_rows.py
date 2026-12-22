"""People insert, delete and rename in a model. That isn't a change to every cell below it.
Checked by hand on 2026-12-22 against files Excel itself rewrote (a 7,600-cell model); here the
formulas are written the way Excel writes them after the same edit."""

import json
import re

import pytest
from openpyxl import Workbook

from relay_artifacts import DocBlock, before, diff_workbooks, extract_workbook, find_moves, find_stale_references
from relay_artifacts.extract import Cell, WorkbookCells

BASE = [
    ["$ in millions", "FY2026", "FY2027", "FY2028"],
    ["Revenue", 1000, 1100, 1200],
    ["Costs", 600, 640, 700],
    ["EBITDA", ("=B2-B3", 400), ("=C2-C3", 460), ("=D2-D3", 500)],
    ["Net debt", 1650, 1600, 1500],
    ["Total of the above", ("=SUM(B2:B5)", 3650), ("=SUM(C2:C5)", 3800), ("=SUM(D2:D5)", 3900)],
    ["Target price ($)", 62, 70, 80],
]


def book(sheets: dict[str, list[list]]) -> WorkbookCells:
    """Rows of values; (formula, saved result) for a formula. Labels and headings as extract does."""
    out = WorkbookCells()
    for name, rows in sheets.items():
        head: dict[int, str] = {}
        for r, row in enumerate(rows, 1):
            label = ""
            for c, v in enumerate(row):
                if v is None:
                    continue
                formula, value = v if isinstance(v, tuple) else (None, v)
                loc = f"{name}!{'ABCDEFGH'[c]}{r}"
                out.cells[loc] = Cell(loc, value, formula, False, label, head.get(c, ""))
                if isinstance(value, str):
                    label, head[c] = value, value
    return out


def shift(rows, at, by=1):
    """The formulas after `by` rows were put in above row `at`."""
    def f(v):
        if not isinstance(v, tuple):
            return v
        return re.sub(r"([A-Z])(\d+)", lambda m: f"{m[1]}{int(m[2]) + (by if int(m[2]) >= at else 0)}", v[0]), v[1]

    return [[f(v) for v in row] for row in rows]


def kinds(changes):
    return sorted((c.locator, c.kind) for c in changes)


OLD = book({"Model": BASE})


def test_an_inserted_row_is_the_only_change():
    rows = shift(BASE, 4)
    rows.insert(3, ["Rent", None, None, None])
    assert kinds(diff_workbooks(OLD, book({"Model": rows}))) == [("Model!A4", "added")]


def test_a_real_change_next_to_an_inserted_row_is_found():
    rows = shift(BASE, 3)
    rows.insert(2, ["Rent", 5, 5, 5])
    rows[7][1] = 51
    new = book({"Model": rows})
    changes = diff_workbooks(OLD, new)
    assert ("Model!B8", "value_changed") in kinds(changes) and len([c for c in changes if c.kind == "value_changed"]) == 1
    found = find_stale_references(changes, new, [DocBlock("Deck", "1", "A target price of $62"), DocBlock("Deck", "2", "Net debt of $1,650m")])
    assert [(f.matched_text, f.suggested, f.confidence) for f in found] == [("$62", "$51", "definite")]


def test_a_deleted_row():
    rows = shift(BASE[:4] + BASE[5:], 5, -1)
    rows[4] = ["Total of the above"] + [(f, v - d) for (f, v), d in zip(rows[4][1:], (1650, 1600, 1500), strict=True)]
    new = book({"Model": rows})
    got = diff_workbooks(OLD, new)
    assert {c.label for c in got if c.kind == "removed"} == {"", "Net debt"}
    assert sorted(c.kind for c in got) == ["removed"] * 4 + ["value_changed"] * 3  # the row, and the totals it was part of
    assert all(c.locator.endswith("(older version)") for c in got if c.kind == "removed")  # row 5 is another row now
    # "=SUM(B2:B5)" lost its last row and became "=SUM(B2:B4)", which is no change either.


def test_an_inserted_column():
    letters = {"B": "B", "C": "D", "D": "E"}
    rows = [[re.sub(r"([B-D])(\d)", lambda m: letters[m[1]] + m[2], v[0]) and (re.sub(r"([B-D])(\d)", lambda m: letters[m[1]] + m[2], v[0]), v[1]) if isinstance(v, tuple) else v for v in row] for row in BASE]
    for row in rows:
        row.insert(2, None)
    rows[0][2], rows[1][2] = "Q4 only", 260
    assert kinds(diff_workbooks(OLD, book({"Model": rows}))) == [("Model!C1", "added"), ("Model!C2", "added")]


def test_a_renamed_sheet_and_formulas_that_point_to_it():
    a = book({"Shares & EPS": BASE, "Out": [["EPS check", ("='Shares & EPS'!B5*2", 3300)], ["Text", ('="see B5 "&\'Shares & EPS\'!$B$5', "see B5 1650")]]})
    rows = shift(BASE, 2)
    rows.insert(1, ["Note", None, None, None])
    b = book({"EPS": rows, "Out": [["EPS check", ("=EPS!B6*2", 3300)], ["Text", ('="see B5 "&EPS!$B$6', "see B5 1650")]]})
    assert kinds(diff_workbooks(a, b)) == [("EPS!A2", "added")]


def test_repeated_labels_and_changed_notes():
    a = book({"S": [["Valuation", f"item {i}", f"note {i}"] for i in range(30)]})
    rows = [["Valuation", f"item {i}", f"note {i}"] for i in range(30) if i != 12]
    rows[20][2] = "a new note"
    got = diff_workbooks(a, book({"S": rows}))
    assert sorted(c.kind for c in got) == ["removed"] * 3 + ["value_changed"]


def test_nothing_moves_without_a_reason():
    rows = [list(r) for r in BASE]
    rows[1][0], rows[4][1] = "Net revenue", 1700  # a new label and a new number, in place
    rows[5][1] = ("=SUM(B2:B5)", 3700)
    got = diff_workbooks(OLD, book({"Model": rows}))
    assert ("Model!A2", "value_changed") in kinds(got) and ("Model!B5", "value_changed") in kinds(got) and len(got) == 3
    assert not find_moves(OLD, book({"Model": rows})).any


def test_where_a_cell_was_before():
    rows = shift(BASE, 4)
    rows.insert(3, ["Rent", None, None, None])
    moves = find_moves(OLD, book({"Model 2": rows}))
    runs = json.loads(json.dumps(moves.runs()))
    assert before(runs, "Model 2!B8") == "Model!B7" and before(runs, "Model 2!B2") == "Model!B2"
    assert before(runs, "Model 2!B4") is None and before(runs, "Other!B4") == "Other!B4" and before(None, "Model!B4") == "Model!B4"
    assert moves.locator("Model!B7") == "Model 2!B8"


def test_an_unused_input_is_not_called_unrecalculated():
    def model(a, b, result):
        return book({"M": [["Used", a], ["Not used", b], ["Pick", ("=IF(TRUE,B1,B2)", a)], ["Other", ("=IF(TRUE,1,B2)", 1)], ["Double", ("=B1*2", result)]]})

    assert {c.kind for c in diff_workbooks(model(1, 5, 2), model(3, 6, 6))} == {"value_changed"}  # Double moved, so Excel recalculated
    assert "possibly_stale" in {c.kind for c in diff_workbooks(model(1, 5, 2), model(1, 6, 2))}  # nothing did, so it can't be told


def test_a_large_sheet_is_quick(tmp_path):
    import time

    def big(extra):
        wb = Workbook()
        n = 0
        for r in range(4000):
            if extra and r in (50, 3900):
                n += 1
                wb.active.cell(r + n, 1, "extra")
            wb.active.cell(r + n + 1, 1, f"line {r % 700}")
            wb.active.cell(r + n + 1, 2, r * 1.5)
        p = tmp_path / f"{extra}.xlsx"
        wb.save(p)
        return extract_workbook(p)

    a, b = big(False), big(True)
    t = time.time()
    got = diff_workbooks(a, b)
    assert time.time() - t < 20 and len(got) == 2


@pytest.mark.parametrize("old, new", [
    ("=LOG10(B7)+B7", "=LOG10(B8)+B8"), ("=$B$7+B$7+$B7", "=$B$8+B$8+$B8"), ("=SUM(B2:B7)", "=SUM(B2:B8)"), ('="B7"&B7', '="B7"&B8'), ("=Other!B7+B7", "=Other!B7+B8"),
    ("=Rate_B7*B7", "=Rate_B7*B8"),
])
def test_formulas_are_rewritten_like_excel_does(old, new):
    rows = shift(BASE, 4)
    rows.insert(3, ["Rent", None, None, None])
    moves = find_moves(OLD, book({"Model": rows}))
    assert moves.formula(old, "Model") == new
