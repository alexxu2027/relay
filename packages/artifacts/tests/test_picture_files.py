"""Pictures in decks and write-ups, and numbers an AI read off them."""

import io

import pytest
from docx import Document
from docx.shared import Inches as DocInches
from openpyxl import Workbook
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from relay_artifacts.numbers import find_numbers
from relay_artifacts import (
    DocBlock, diff_workbooks, extract_workbook, find_stale_references, list_pictures, picture_blocks, picture_bytes, plain_place, trace_numbers, unread_parts,
)
from relay_artifacts.trace import Link


def image(colour="navy", kind="PNG"):
    out = io.BytesIO()
    Image.new("RGB", (60, 40), colour).save(out, kind)
    return out.getvalue()


def add(slide, data, w=4.0, h=3.0):
    return slide.shapes.add_picture(io.BytesIO(data), Inches(1), Inches(1), Inches(w), Inches(h))


def test_pictures_in_a_deck(tmp_path):
    prs = Presentation()
    one, two, three = (prs.slides.add_slide(prs.slide_layouts[6]) for _ in range(3))
    for s in (one, two, three):
        add(s, image("red"), 1, 0.4)  # the logo
    chart = image()
    add(one, chart)
    add(three, chart)  # the same chart again
    cropped = add(two, chart)
    cropped.crop_left = 0.25
    add(two, image(kind="JPEG"))
    add(two, image(kind="TIFF"))
    group = three.shapes.add_group_shape()
    group.shapes.add_picture(io.BytesIO(image("green")), Inches(1), Inches(1), Inches(3), Inches(3))
    prs.save(tmp_path / "d.pptx")
    got = list_pictures(tmp_path / "d.pptx")
    assert [(p.locator, p.places, p.kind) for p in got] == [
        ("slide 1, [picture 1]", "slides 1, 3", "image/png"),
        ("slide 2, [picture 1]", "slide 2", "image/png"),
        ("slide 2, [picture 2]", "slide 2", "image/jpeg"),
        ("slide 2, [picture 3]", "slide 2", ""),  # no AI app shows this format
        ("slide 3, [picture 2]", "slide 3", "image/png"),
    ]
    assert got[1].crop == (0.25, 0, 0, 0) and got[0].id != got[1].id  # another crop shows something else
    assert picture_bytes(tmp_path / "d.pptx", got[0].id) == chart and picture_bytes(tmp_path / "d.pptx", "nope") == b""
    assert unread_parts(tmp_path / "d.pptx") == []


def test_pictures_in_a_write_up(tmp_path):
    doc = Document()
    doc.add_picture(io.BytesIO(image()), DocInches(5))
    doc.add_picture(io.BytesIO(image("red")), DocInches(0.5))
    doc.add_picture(io.BytesIO(image("green")), DocInches(5))
    doc.save(tmp_path / "w.docx")
    got = list_pictures(tmp_path / "w.docx")
    assert [(p.locator, p.places) for p in got] == [("[picture 1]", "picture 1"), ("[picture 2]", "picture 2")]
    # An edit elsewhere in the file leaves the pictures the same, so nobody has to read them again.
    doc.add_paragraph("More text")
    doc.save(tmp_path / "w2.docx")
    assert [p.id for p in list_pictures(tmp_path / "w2.docx")] == [p.id for p in got]


@pytest.mark.parametrize("locator, says", [
    ("slide 3, [picture 1] r2c2", "slide 3 picture 1"), ("[picture 2] r1c1", "picture 2"), ("[picture 2]", "picture 2"),
    ("slide 3, Picture 1", None), ("table 1 r2c3", None),
])
def test_places_read_like_people_say_them(locator, says):
    assert plain_place(locator) == says


@pytest.fixture
def books(tmp_path):
    def book(name, rows):
        wb = Workbook()
        for r in rows:
            wb.active.append(r)
        wb.save(tmp_path / name)
        return extract_workbook(tmp_path / name)

    old = [["12-month target price ($)", 77], ["Bear case value per share ($)", 52], ["Bull case value per share ($)", 119]]
    return book("1.xlsx", old), book("2.xlsx", [[a, {77: 81, 52: 50}.get(b, b)] for a, b in old])


FOOTBALL = [{"text": "$77", "label": "Target"}, {"text": "$52", "label": "Bear to bull case (15.9x)"}, {"text": "$119", "label": "Bear to bull case (15.9x)"}]


def test_old_numbers_in_a_picture_are_never_certain(books):
    blocks = picture_blocks("W.docx", "[picture 4]", "12-month target price", FOOTBALL, "Ann's AI")
    got = {r.matched_text: r for r in find_stale_references(diff_workbooks(*books), books[1], blocks)}
    assert set(got) == {"$77", "$52"} and got["$77"].suggested == "$81"
    assert all(r.confidence == "review" and "Read from a picture by Ann's AI" in r.reason for r in got.values())
    # The same words in the text itself are certain, so it's the picture that makes the difference.
    text = [DocBlock("W.docx", "para 1", "12-month target price: $77")]
    assert [r.confidence for r in find_stale_references(diff_workbooks(*books), books[1], text)] == ["definite"]


def test_places_dont_depend_on_the_order_an_ai_lists_numbers_in():
    def places(numbers):
        return {(b.locator, b.text) for b in picture_blocks("W.docx", "[picture 4]", "", numbers, "Ann's AI")}

    assert places(FOOTBALL) == places(FOOTBALL[::-1]) and places(FOOTBALL[:1]) < places(FOOTBALL)


@pytest.mark.parametrize("text, value", [("2,000", 2000), ("$.55", 0.55), (".5%", 0.5)])
def test_numbers_that_used_to_be_skipped(text, value):
    assert [m.value for m in find_numbers(f"about {text} here")] == [value] and find_numbers("in 2027") == []


def test_tracing_numbers_in_a_picture(books):
    blocks = picture_blocks("W.docx", "[picture 4]", "", FOOTBALL, "Ann's AI")
    rows = trace_numbers(blocks, {"M.xlsx": books[1]}, {"M.xlsx": find_stale_references(diff_workbooks(*books), books[1], blocks)})
    assert [r.text for r in rows] == ["$77", "15.9x", "$52", "$119"]  # a name both ends share is looked at once
    by = {r.text: r for r in rows}
    assert by["$77"].status == "check" and by["$119"].status == "match" and all(r.read_by == "Ann's AI" and "Read from a picture" in r.reason for r in rows)
    assert "Target" in by["$77"].snippet
    # Even when a person confirmed the cell: the AI may have misread the picture.
    link = {by["$77"].key: Link("M.xlsx", "Sheet!B1", "12-month target price ($)")}
    again = {r.text: r for r in trace_numbers(blocks, {"M.xlsx": books[1]}, {}, link)}["$77"]
    assert (again.status, again.suggested, again.confirmed) == ("check", "$81", True)
