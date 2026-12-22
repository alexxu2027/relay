"""How people write numbers in decks and memos, checked against a model that changed."""

import pytest
from openpyxl import Workbook

from relay_artifacts import DocBlock, diff_workbooks, extract_workbook, find_stale_references

ROWS = [  # label, before, after, number format
    ("FY2027 free cash flow ($m)", -45.2, -61.8, None),
    ("FY2027 net income ($m)", -12.5, 8.4, None),
    ("FY2027 EBITDA margin (%)", 18, 16, None),
    ("Base EV/EBITDA multiple (x)", 15, 14, None),
    ("12-month target price ($)", 62, 51, None),
    ("Current share price ($)", 45.25, 41.1, None),
    ("WACC", 0.095, 0.102, "0.0%"),
]


@pytest.fixture(scope="module")
def check(tmp_path_factory):
    def book(col):
        wb = Workbook()
        for r, row in enumerate(ROWS, 3):
            wb.active[f"A{r}"], wb.active[f"C{r}"] = row[0], row[col]
            if row[3]:
                wb.active[f"C{r}"].number_format = row[3]
        p = tmp_path_factory.mktemp("m") / f"v{col}.xlsx"
        wb.save(p)
        return extract_workbook(p)

    old, new = book(1), book(2)
    changes = diff_workbooks(old, new)
    return lambda text: [(r.confidence, r.matched_text, r.suggested) for r in find_stale_references(changes, new, [DocBlock("Deck", "slide 1", text)])]


@pytest.mark.parametrize("text", [
    "Free cash flow of ($45.2)m in FY2027", "FY2027 free cash flow of -$45.2m", "We expect to burn $45.2m of free cash flow in FY2027",
    "FY2027 FCF: $(45.2)m", "FY2027 FCF of ($45.2 million)",
])
def test_a_negative_number_is_found_however_it_is_written(check, text):
    (found,) = check(text)
    assert found[0] == "definite" and found[2] == "$61.8m" and "(" not in found[1] and ")" not in found[1]


def test_a_rounded_loss_goes_to_a_person(check):
    assert [f[0] for f in check("FY2027 FCF: $(45)m")] == ["review"]


def test_a_loss_that_became_a_profit_goes_to_a_person_with_its_sign(check):
    assert check("A FY2027 net income loss of $12.5m") == [("review", "$12.5m", "$8.4m")]


def test_the_new_number_is_not_flagged(check):
    for text in ("FY2027 free cash flow of ($61.8)m", "EBITDA margin of 16 percent in FY2027", "WACC of 10.2 per cent", "14 turns of EBITDA"):
        assert check(text) == [], text


@pytest.mark.parametrize("text, said", [
    ("EBITDA margin of 18 percent in FY2027", "18 percent"), ("A WACC of 9.5 per cent", "9.5 per cent"), ("An EV/EBITDA multiple of 15 turns", "15 turns"),
])
def test_units_in_words(check, text, said):
    assert [f[:2] for f in check(text)] == [("definite", said)]


def test_price_alone_does_not_make_it_the_target_price(check):
    assert [f[0] for f in check("Ticket prices average $62")] == ["review"]
    assert [f[0] for f in check("Our price target is $62")] == ["definite"]
    assert [f[0] for f in check("The stock price is $45.25")] == ["definite"]


def test_percentage_points_and_brackets_around_words_are_left_alone(check):
    for text in ("Up 18 percentage points", "The arena (15) opened", "18 (see note) m"):
        assert not [f for f in check(text) if f[0] == "definite"], text
