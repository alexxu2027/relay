"""Where did this number come from? Matching document numbers to model cells."""

import pytest
from openpyxl import Workbook

from relay_artifacts import extract_document, extract_workbook, find_stale_references, synthetic, trace_numbers, unread_parts
from relay_artifacts.diff import diff_workbooks
from relay_artifacts.extract import DocBlock
from relay_artifacts.trace import Link


@pytest.fixture(scope="module")
def sphere(tmp_path_factory):
    f = synthetic.build(tmp_path_factory.mktemp("s"))
    old, new = extract_workbook(f.model_v1), extract_workbook(f.model_v2)
    out = {}
    for doc in (f.deck, f.writeup):
        blocks = extract_document(doc)
        out[doc.name] = trace_numbers(blocks, {"Model.xlsx": new}, {"Model.xlsx": find_stale_references(diff_workbooks(old, new), new, blocks)})
    return out


def rows(traced, where):
    return [(t.text, t.status, [s.cell for s in t.sources]) for t in traced if t.locator.startswith(where)]


def test_sphere_deck(sphere):
    d = sphere["Deck.pptx"]
    assert rows(d, "slide 1") == [("$420m", "old", ["Assumptions!C5"])]
    assert rows(d, "slide 2, Body")[-1] == ("$62", "old", ["Valuation!F20"])
    assert rows(d, "slide 3") == [("$300m", "match", ["Assumptions!C6"])]
    assert rows(d, "slide 4") == [("$420m", "match", ["Assumptions!C7"])]
    assert rows(d, "slide 5")[0][1] == "check"  # no year: could be the old FY2027 or the current FY2028
    assert rows(d, "slide 6")[0][1] == "check"


def test_sphere_writeup(sphere):
    w = sphere["Writeup.docx"]
    assert rows(w, "para 2") == [("$420,000,000", "old", ["Assumptions!C5"])]
    assert rows(w, "para 4") == [("62%", "none", [])]
    assert rows(w, "para 6") == [("$420 million", "match", ["Assumptions!C7"])]


@pytest.fixture(scope="module")
def book(tmp_path_factory):
    """Laid out like a real model: years across the top, percents stored as fractions, a summary
    page that repeats cells, and a comps table with what the numbers are in the column heading."""
    wb = Workbook()
    m = wb.active
    m.title = "Model"
    m.append(["$ in millions", "FY25A", "FY26E", 2027])
    m.append(["Revenue ($m)", 1012.4, 1138.2, 1300.0])
    m.append(["EBITDA margin", 0.121, 0.135, 0.15])
    m.append(["Net loss ($m)", -45, -20, 5])
    for c in m[3][1:]:
        c.number_format = "0.0%"
    s = wb.create_sheet("Summary")
    s.append(["Revenue ($m)", 1300.0])
    s.append(["Target price ($)", 50.97])
    s["D1"] = "=Model!D2"
    c = wb.create_sheet("Comps")
    c.append(["Company", "EV / EBITDA (x)"])
    c.append(["Acme", 11.24])
    c.append(["Bolt", 9.8])
    p = tmp_path_factory.mktemp("b") / "b.xlsx"
    wb.save(p)
    return extract_workbook(p)


def one(text, book, links=None, where="para 1"):
    got = trace_numbers([DocBlock("d", where, text)], {"b.xlsx": book}, None, links)
    assert len(got) == 1, got
    return got[0]


@pytest.mark.parametrize(
    "text, cell, status",
    [
        ("FY2026 revenue of $1,138m", "Model!C2", "match"),
        ("Revenue reached $1.01bn in FY2025", "Model!B2", "match"),
        ("EBITDA margin of 13.5% in FY26E", "Model!C3", "match"),
        ("a net loss of $45m in FY2025", "Model!B4", "match"),
        ("Our target price is $51", "Summary!B2", "match"),
        ("Acme trades at 11.2x EBITDA", "Comps!B2", "match"),
        ("margin of 14.1% in FY2026", None, "none"),
        ("FY2025 revenue of $1,138m", None, "none"),  # right number, wrong year
    ],
)
def test_real_model_layouts(book, text, cell, status):
    t = one(text, book)
    assert t.status == status and (cell is None or [s.cell for s in t.sources] == [cell])


def test_percent_is_shown_as_a_percent(book):
    assert one("EBITDA margin of 13.5% in FY2026", book).sources[0].shown == "13.5%"


def test_several_cells_are_listed_not_picked(book):
    t = one("FY2027 revenue of $1,300m", book)
    # Summary!B1 has the same number typed in, with no year, so the year settles it.
    assert t.status == "match" and t.sources[0].cell == "Model!D2"
    t = one("Revenue of $1,300m", book)
    assert t.status == "check" and {s.cell for s in t.sources} >= {"Model!D2", "Summary!B1"}


def test_small_bare_numbers_are_left_out(book):
    assert trace_numbers([DocBlock("d", "p", "3 reasons to buy, in 12 months")], {"b.xlsx": book}) == []


def test_a_short_number_with_no_context_needs_a_person(book):
    wb_text = one("We like the $20m idea", book)
    assert wb_text.status == "check"


def test_a_confirmed_cell_is_remembered_while_the_words_stay(book):
    first = one("Revenue of $1,300m", book)
    link = {first.key: Link("b.xlsx", "Summary!B1", "Revenue ($m)")}
    t = one("Revenue of $1,300m", book, link)
    assert (t.status, t.confirmed, [s.cell for s in t.sources]) == ("match", True, ["Summary!B1"])
    t = one("Revenue of $1,250m", book, link, where="para 9")  # number and place changed, words didn't
    assert (t.status, t.suggested) == ("old", "$1,300m")
    assert not one("Total sales of $1,300m", book, link).confirmed
    t = one("Revenue of $1,300m", book, {first.key: Link("b.xlsx", "Summary!B1", "Something else")})
    assert t.status == "check" and "changed place" in t.reason
    assert one("Revenue of $1,300m", book, {first.key: Link(None, None)}).status == "outside"


def test_identical_text_twice_gets_two_keys_and_numbers_in_a_table_too(book):
    b = [DocBlock("d", "para 1", "Price $51"), DocBlock("d", "para 2", "Price $51"), DocBlock("d", "t r5c2", "$51"), DocBlock("d", "t r6c2", "$51")]
    assert len({t.key for t in trace_numbers(b, {"b.xlsx": book})}) == 4


def test_a_rounded_old_number_is_found(tmp_path):
    def model(p, v):
        wb = Workbook()
        wb.active.append(["Target price ($)", v])
        wb.save(p)
        return extract_workbook(p)

    a, b = model(tmp_path / "a.xlsx", 50.97), model(tmp_path / "b.xlsx", 44.2)
    doc = [DocBlock("d", "p", "Target price of $51")]
    r = find_stale_references(diff_workbooks(a, b), b, doc)
    assert [(x.confidence, x.suggested) for x in r] == [("review", "$44.2")]
    same = model(tmp_path / "c.xlsx", 51.1)
    assert find_stale_references(diff_workbooks(a, same), same, doc) == []  # still rounds to $51


def test_parts_that_are_not_read_are_named(tmp_path):
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[5])
    cd = CategoryChartData()
    cd.categories = ["a"]
    cd.add_series("s", (1,))
    s.shapes.add_chart(XL_CHART_TYPE.PIE, Inches(1), Inches(1), Inches(3), Inches(3), cd)
    prs.save(tmp_path / "d.pptx")
    assert unread_parts(tmp_path / "d.pptx") == ["1 chart (slide 1)"]


def test_a_large_model_is_quick():
    import time

    from relay_artifacts.extract import Cell, WorkbookCells

    cells = {f"S!B{i}": Cell(f"S!B{i}", i * 1.37, None, False, f"Row {i % 500} revenue ($m)") for i in range(1, 60_001)}
    blocks = [DocBlock("d", f"para {i}", f"Revenue of ${i * 13.7:.1f}m") for i in range(1, 300)]
    t = time.perf_counter()
    trace_numbers(blocks, {"m": WorkbookCells(cells=cells)})
    assert time.perf_counter() - t < 10


@pytest.fixture(scope="module")
def pitch(tmp_path_factory):
    """The habits of a real pitch model: the unit once at the top, two heading rows, $000 rows."""
    wb = Workbook()
    w = wb.active
    w.title = "Build"
    for r in (["Co: revenue build"], ["Operating build | $M unless noted | Calendar quarters"], [], ["$M", "3Q26", "FY26E", "FY27E"], [None, "Actual", "Estimate", "Estimate"],
              ["Revenue per show ($000)", 468.46, 585.1, 540], ["Total AOI", 60.2, 188.1, 206.95], ["Stop price ($)", 176, 176, 176]):
        w.append(r)
    s = wb.create_sheet("Scenarios")
    s.append(["$M", "Base", "Bull"])
    s.append(["FY27E: Total AOI", "=Build!D7*1", 290.4])
    p = tmp_path_factory.mktemp("p") / "p.xlsx"
    wb.save(p)
    return extract_workbook(p)


@pytest.mark.parametrize("text, cell, status", [
    ("Revenue per show fell to $468K in 3Q26", "Build!B6", "match"),
    ("FY27E revenue per show of $540K", "Build!D6", "match"),
    ("Our FY27 total AOI is $207M", "Build!D7", "match"),
    ("Total AOI FY27E: 207", "Build!D7", "match"),
    ("FY26 revenue per show of $468K", None, "none"),  # a quarter isn't the year
    ("they cut the target to $176", "Build!B8", "check"),
])
def test_the_habits_of_a_real_pitch_model(pitch, text, cell, status):
    t = one(text, pitch)
    assert t.status == status and (cell is None or cell in [s.cell for s in t.sources])


@pytest.mark.parametrize("text", ["As of 11/23/26", "Report on November 24", "weighted 25/50/25", "in 3Q26 and Q4 2025", "at 3:36 PM", "2026-11-23"])
def test_dates_and_weights_are_not_numbers_to_check(pitch, text):
    assert trace_numbers([DocBlock("d", "para 1", text)], {"p": pitch}) == []


def test_someone_elses_number_is_only_a_maybe(tmp_path):
    def model(p, v):
        wb = Workbook()
        wb.active.append(["Risk limit ($)", v])
        wb.save(p)
        return extract_workbook(p)

    a, b = model(tmp_path / "a.xlsx", 160), model(tmp_path / "b.xlsx", 176)
    r = find_stale_references(diff_workbooks(a, b), b, [DocBlock("d", "p", "The broker cut its target from $190 to $160"), DocBlock("d", "q", "Our risk limit is $160")])
    assert [x.confidence for x in r] == ["review", "definite"]


def test_zeros_and_unit_headings_are_left_out(pitch):
    assert trace_numbers([DocBlock("d", "t r1c1", "Revenue per show ($000)"), DocBlock("d", "t r2c2", "$0")], {"p": pitch}) == []
