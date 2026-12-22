"""Numbers people forget to update: in charts, page headers, footnotes and text boxes."""

import pytest
from docx import Document
from docx.oxml import parse_xml
from openpyxl import Workbook
from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from relay_artifacts import diff_workbooks, extract_document, extract_workbook, find_stale_references, trace_numbers, unread_parts


def deck(path, *charts):
    prs = Presentation()
    for kind, data, title in charts:
        s = prs.slides.add_slide(prs.slide_layouts[6])
        c = s.shapes.add_chart(kind, Inches(1), Inches(1), Inches(4), Inches(3), data).chart
        c.has_title = bool(title)
        if title:
            c.chart_title.text_frame.text = title
        yield c
    prs.save(path)


def bars(cats, fmt="General", **series):
    d = CategoryChartData(number_format=fmt)
    d.categories = cats
    for n, v in series.items():
        d.add_series(n.replace("_", " "), v)
    return d


@pytest.fixture
def model(tmp_path):
    def book(name, rows):
        wb = Workbook()
        for r in rows:
            wb.active.append(r)
        wb.save(tmp_path / name)
        return extract_workbook(tmp_path / name)

    old = [["FY2027 base EBITDA ($m)", 206.95], ["FY2028 base EBITDA ($m)", 250], ["12-month target price ($)", 77], ["FY2027 EBITDA margin (%)", 18]]
    new = [[a, {206.95: 190.1, 77: 81, 18: 16}.get(b, b)] for a, b in old]
    return book("1.xlsx", old), book("2.xlsx", new)


def flagged(model, path):
    return {(r.locator.split(", ")[-1], r.matched_text, r.suggested) for r in find_stale_references(diff_workbooks(*model), model[1], extract_document(path))}


def test_old_numbers_in_charts_are_found(tmp_path, model):
    p = tmp_path / "d.pptx"
    list(deck(p, (XL_CHART_TYPE.COLUMN_CLUSTERED, bars(["FY2027", "FY2028"], Base_EBITDA=(207.0, 250.0)), None),
              (XL_CHART_TYPE.BAR_CLUSTERED, bars(["Bear", "Base"], '"$"#,##0', Target=(50, 77)), "12-month target price"),
              (XL_CHART_TYPE.LINE, bars(["FY2027"], "0%", EBITDA_margin=(0.18,)), None)))
    got = flagged(model, p)
    assert {(m, s) for _, m, s in got} == {("207", "$190.1m"), ("$77", "$81"), ("18%", "16%")}
    assert unread_parts(p) == []


def test_a_chart_reads_like_a_table(tmp_path):
    p = tmp_path / "d.pptx"
    d = bars(["FY26", "FY27"], Revenue=(10.5, 0), Costs=(-4, None))
    for c in deck(p, (XL_CHART_TYPE.COLUMN_STACKED, d, "Plan")):
        pass
    got = {b.locator.split(" chart ")[1]: b.text for b in extract_document(p)}
    assert got == {"r1c1": "Plan", "r1c2": "Revenue", "r2c1": "FY26", "r3c1": "FY27", "r2c2": "10.5", "r1c3": "Costs", "r2c3": "-4"}  # no zeros, no blanks


def test_invisible_bars_are_left_out(tmp_path):
    p = tmp_path / "d.pptx"
    for c in deck(p, (XL_CHART_TYPE.COLUMN_STACKED, bars(["a"], holder=(123,), shown=(45,)), None)):
        c.plots[0].series[0].format.fill.background()
    assert [b.text for b in extract_document(p) if b.text in ("123", "45", "holder")] == ["45"]


def test_price_histories_and_unknown_charts_are_named_as_not_read(tmp_path):
    xy = XyChartData()
    xy.add_series("dots").add_data_point(1, 2)
    p = tmp_path / "d.pptx"
    list(deck(p, (XL_CHART_TYPE.LINE, bars([f"day {i}" for i in range(60)], Price=[50.0 + i for i in range(60)]), None), (XL_CHART_TYPE.XY_SCATTER, xy, None)))
    assert unread_parts(p) == ["2 charts (slides 1, 2)"] and not trace_numbers(extract_document(p), {})


BOX = """<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">
<w:r><w:t>Beside the box. </w:t></w:r><w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:txbxContent><w:p><w:r><w:t>Target price </w:t></w:r><w:r><w:t>$77</w:t></w:r></w:p></w:txbxContent></mc:Choice>
<mc:Fallback><w:txbxContent><w:p><w:r><w:t>Target price $77</w:t></w:r></w:p></w:txbxContent></mc:Fallback></mc:AlternateContent></w:r></w:p>"""


def test_headers_and_text_boxes_in_word(tmp_path, model):
    doc = Document()
    doc.add_paragraph("Nothing here.")
    doc.sections[0].header.paragraphs[0].text = "Short | 12-month target price $77"
    doc.sections[0].footer.paragraphs[0].text = "FY2027 EBITDA margin 16%"
    doc.add_section()
    doc.sections[1].header.is_linked_to_previous = False
    doc.sections[1].header.paragraphs[0].text = "Short | 12-month target price $77"
    doc.element.body.insert(1, parse_xml(BOX))
    p = tmp_path / "w.docx"
    doc.save(p)
    got = [(b.locator, b.text) for b in extract_document(p)]
    assert ("header line 1", "Short | 12-month target price $77") in got and ("text box 1, line 1", "Target price $77") in got
    assert len([1 for _, t in got if "$77" in t]) == 2  # once each, not once per section or per Word version
    assert {(a, b) for a, b, _ in flagged(model, p)} == {("header line 1", "$77"), ("line 1", "$77")}
    assert unread_parts(p) == []
