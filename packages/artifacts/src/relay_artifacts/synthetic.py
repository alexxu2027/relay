"""Generate the synthetic Sphere-style fixture from docs/spec/08_EVALUATION.md.

All numbers are invented. Model v1: FY2027 base EBITDA $420m, downside $300m, target $62.
Model v2: base EBITDA $365m, target $51, downside unchanged.

Traps included on purpose:
- FY2028 base EBITDA is also $420m and does not change (same number, different period)
- unit variants: $420m, $420,000,000, $420 million
- "62%" margin that must not match the $62 target
- a formatting-only change in v2
- v2_stale: inputs changed but the saved target result was not recalculated
"""

from __future__ import annotations

import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

TARGET_FORMULA = "=(Assumptions!C5*Assumptions!C8-Assumptions!C9)/Assumptions!C10"


@dataclass(frozen=True)
class SyntheticProject:
    model_v1: Path
    model_v2: Path
    model_v2_stale: Path
    model_v2_no_cache: Path
    deck: Path
    writeup: Path


def _set_cached_values(path: Path, sheet_index: int, values: dict[str, float]) -> None:
    """openpyxl cannot save formula results. Write them into the sheet XML directly,
    the way Excel would after recalculating."""
    member = f"xl/worksheets/sheet{sheet_index}.xml"
    tmp = Path(tempfile.mkdtemp())
    try:
        with zipfile.ZipFile(path) as z:
            z.extractall(tmp)
            names = z.namelist()
        xml_path = tmp / member
        xml = xml_path.read_text(encoding="utf-8")
        for coord, val in values.items():
            pat = re.compile(rf'(<c r="{coord}"[^>]*>)(<f>.*?</f>)(?:<v\s*/>|<v>.*?</v>)?(</c>)')
            xml, n = pat.subn(lambda m: f"{m.group(1)}{m.group(2)}<v>{val}</v>{m.group(3)}", xml)
            if n != 1:
                raise RuntimeError(f"could not set cached value for {coord}")
        xml_path.write_text(xml, encoding="utf-8")
        path.unlink()
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name in names:
                z.write(tmp / name, name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _model(path: Path, base_2027: float, bold_title: bool, cached_target: float | None) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    a = wb.active
    a.title = "Assumptions"
    a["A1"] = "Assumptions (synthetic data)"
    if bold_title:
        a["A1"].font = Font(bold=True)
    rows = [
        (5, "FY2027 base EBITDA ($m)", base_2027),
        (6, "FY2027 downside EBITDA ($m)", 300),
        (7, "FY2028 base EBITDA ($m)", 420),
        (8, "Base EV/EBITDA multiple (x)", 15),
        (9, "Net debt ($m)", 1650),
        (10, "Diluted shares (m)", 75),
    ]
    for r, label, value in rows:
        a[f"A{r}"] = label
        a[f"C{r}"] = value
    v = wb.create_sheet("Valuation")
    v["A20"] = "12-month target price ($)"
    v["F20"] = TARGET_FORMULA
    wb.save(path)
    if cached_target is not None:
        _set_cached_values(path, 2, {"F20": cached_target})
    return path


def _deck(path: Path) -> Path:
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    layout = prs.slide_layouts[5]  # title only

    def slide(title: str, body: str | None = None, notes: str | None = None):
        s = prs.slides.add_slide(layout)
        s.shapes.title.text = title
        if body:
            tb = s.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(1))
            tb.name = "Body"
            tb.text_frame.text = body
        if notes:
            s.notes_slide.notes_text_frame.text = notes
        return s

    slide("FY2027 base EBITDA of $420m sits below consensus")  # 1 definite
    slide("Valuation", "12-month target $62", notes="Target moved? Check $62.")  # 2 definite x2
    slide("Downside", "Downside EBITDA $300m")  # 3 unchanged
    slide("Out-year", "FY2028 base EBITDA $420m")  # 4 other period
    slide("Upside", "EBITDA could reach $420m")  # 5 review (no year)
    s6 = slide("Summary table")
    tbl = s6.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(1)).table
    tbl.cell(0, 0).text, tbl.cell(0, 1).text = "Metric", "Value"
    tbl.cell(1, 0).text, tbl.cell(1, 1).text = "Base EBITDA", "$420m"  # 6 review
    prs.save(str(path))
    return path


def _writeup(path: Path) -> Path:
    from docx import Document

    d = Document()
    d.add_heading("Synthetic pitch write-up", level=1)  # para 1
    d.add_paragraph("We model FY2027 base EBITDA of $420,000,000.")  # para 2 definite
    d.add_paragraph("Our 12-month target is $62 per share.")  # para 3 definite
    d.add_paragraph("Gross margin of 62% is in line with peers.")  # para 4 no
    d.add_paragraph("The venue catalyst was rejected as unsupported.")  # para 5 no
    d.add_paragraph("In FY2028 we expect base EBITDA of $420 million.")  # para 6 other period
    d.save(str(path))
    return path


def build(directory: str | Path) -> SyntheticProject:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    return SyntheticProject(
        model_v1=_model(d / "Model_v1.xlsx", 420, bold_title=False, cached_target=62),
        model_v2=_model(d / "Model_v2.xlsx", 365, bold_title=True, cached_target=51),
        model_v2_stale=_model(d / "Model_v2_stale.xlsx", 365, bold_title=True, cached_target=62),
        model_v2_no_cache=_model(d / "Model_v2_no_cache.xlsx", 365, bold_title=True, cached_target=None),
        deck=_deck(d / "Deck.pptx"),
        writeup=_writeup(d / "Writeup.docx"),
    )


if __name__ == "__main__":
    import sys

    out = build(sys.argv[1] if len(sys.argv) > 1 else "synthetic")
    print(f"Wrote synthetic files to {out.deck.parent}")
