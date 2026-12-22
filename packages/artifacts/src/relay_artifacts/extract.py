"""Read model, deck and write-up files into plain data. Read-only: inputs are never modified.

Spreadsheet cells keep two things separately:
- formula: the formula text, if the cell has one
- value: the value Excel last saved for the cell (for formulas, the cached result)
A formula cell with no saved result is marked cache_missing. Relay never recalculates
formulas itself, so a cached value is reported as "what the file says", not as verified.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .safety import check_archive

MAX_CELLS = 500_000
MAX_BLOCKS = 50_000


class UnsupportedFile(Exception):
    pass


@dataclass(frozen=True)
class Cell:
    locator: str  # "Sheet!B5"
    value: Any  # literal value, or the cached result of a formula
    formula: str | None
    cache_missing: bool
    label: str  # nearest text to the left in the same row ("" if none)
    header: str = ""  # nearest text or year above in the same column ("" if none)
    unit: float = 1.0  # what the sheet says at the top, such as "$ in millions": 1e6
    shown_as: str = ""  # "percent" or "multiple" when the cell's number format says so


@dataclass
class WorkbookCells:
    cells: dict[str, Cell] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DocBlock:
    document: str  # file name
    locator: str  # "slide 3, Title 1" / "para 4" / "table 1 r2c3" / "line 7"
    text: str


def _is_formula(v: Any) -> bool:
    return isinstance(v, str) and v.startswith("=")


def _plain(v: Any) -> Any:
    """openpyxl hands back an object, not text, for an array formula or a what-if data table."""
    if v is None or isinstance(v, (str, int, float)):
        return v
    kind = type(v).__name__
    if kind == "ArrayFormula":
        text = str(v.text or "")
        return text if text.startswith("=") else f"={text}"
    if kind == "DataTableFormula":
        return f"=TABLE({v.r1 or ''}{',' if v.r2 else ''}{v.r2 or ''})"
    return v


UNIT_ROWS = 8


def _sheet_unit(text: str) -> float:
    """The scale a sheet states once for everything on it: "$ in millions", "$M unless noted"."""
    m = re.search(r"\bin\s+(thousand|million|billion)s?\b|(?<![\w])(?:US)?\$\s?(k|mm?|mn|bn?)\b", text, re.IGNORECASE)
    if m is None:
        return 1.0
    return {"t": 1e3, "k": 1e3, "m": 1e6, "b": 1e9}[(m[1] or m[2])[0].lower()]


def _header_text(v: Any) -> str:
    """What a cell says when it heads a column: words, a year such as 2027, or a date's year."""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, datetime):
        return str(v.year)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 1950 <= v <= 2100 and v == int(v):
        return str(int(v))
    return ""


def _shown_as(number_format: str | None) -> str:
    f = number_format or ""
    if "%" in f:
        return "percent"
    return "multiple" if re.search(r"""0(?:"\s*x\s*"|\\?x)""", f, re.IGNORECASE) else ""


def extract_workbook(path: str | Path) -> WorkbookCells:
    from openpyxl import load_workbook

    path = Path(path)
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise UnsupportedFile(f"{path.name}: only .xlsx and .xlsm are supported")
    check_archive(path)
    wb_f = load_workbook(path, data_only=False, read_only=False)  # formulas
    wb_v = load_workbook(path, data_only=True, read_only=False)  # cached values
    out = WorkbookCells()
    if path.suffix.lower() == ".xlsm":
        out.warnings.append("Macros are ignored and never run.")
    count = 0
    for ws_f in wb_f.worksheets:
        ws_v = wb_v[ws_f.title]
        headers: dict[int, tuple[int, str]] = {}  # column: (row it was last seen in, text)
        unit = 1.0
        for row in ws_f.iter_rows():
            row_label = ""
            for cell in row:
                if isinstance(cell.value, str) and unit == 1.0 and cell.row <= UNIT_ROWS:
                    unit = _sheet_unit(cell.value)
                raw = _plain(cell.value)
                if raw is None:
                    continue
                count += 1
                if count > MAX_CELLS:
                    out.warnings.append(f"Stopped after {MAX_CELLS} cells; file is too large to compare fully.")
                    return out
                cached = ws_v[cell.coordinate].value
                formula = raw if _is_formula(raw) else None
                value = cached if formula else raw
                loc = f"{ws_f.title}!{cell.coordinate}"
                out.cells[loc] = Cell(
                    locator=loc,
                    value=value,
                    formula=formula,
                    cache_missing=formula is not None and cached is None,
                    label=row_label,
                    header=headers.get(cell.column, (0, ""))[1],
                    unit=unit,
                    shown_as=_shown_as(cell.number_format),
                )
                head = _header_text(value)
                if head:
                    at, above = headers.get(cell.column, (0, ""))
                    # Headings can take two rows: "FY27E" with "Estimate" under it.
                    headers[cell.column] = (cell.row, f"{above} {head}"[-200:] if above and at == cell.row - 1 else head)
                if isinstance(raw, str) and not formula and raw.strip():
                    row_label = raw.strip()
    return out


def _pptx_blocks(path: Path) -> list[DocBlock]:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    blocks: list[DocBlock] = []

    def walk(shapes, slide_no: int, prefix: str = "") -> None:
        for shape in shapes:
            name = f"{prefix}{shape.name}"
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                walk(shape.shapes, slide_no, prefix=f"{name}/")
                continue
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                text = shape.text_frame.text.strip()
                if text:
                    blocks.append(DocBlock(path.name, f"slide {slide_no}, {name}", text))
            if getattr(shape, "has_table", False) and shape.has_table:
                for r, row in enumerate(shape.table.rows, 1):
                    for c, cell in enumerate(row.cells, 1):
                        text = cell.text.strip()
                        if text:
                            blocks.append(DocBlock(path.name, f"slide {slide_no}, {name} r{r}c{c}", text))

    prs = Presentation(str(path))
    for i, slide in enumerate(prs.slides, 1):
        walk(slide.shapes, i)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                blocks.append(DocBlock(path.name, f"slide {i}, speaker notes", notes))
    return blocks


def _docx_blocks(path: Path) -> list[DocBlock]:
    from docx import Document

    doc = Document(str(path))
    blocks: list[DocBlock] = []
    for i, p in enumerate(doc.paragraphs, 1):
        text = p.text.strip()
        if text:
            blocks.append(DocBlock(path.name, f"para {i}", text))
    for t, table in enumerate(doc.tables, 1):
        for r, row in enumerate(table.rows, 1):
            for c, cell in enumerate(row.cells, 1):
                text = cell.text.strip()
                if text:
                    blocks.append(DocBlock(path.name, f"table {t} r{r}c{c}", text))
    return blocks


def _text_blocks(path: Path) -> list[DocBlock]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return [DocBlock(path.name, f"line {i}", ln.strip()) for i, ln in enumerate(lines, 1) if ln.strip()]


def extract_document(path: str | Path) -> list[DocBlock]:
    path = Path(path)
    ext = path.suffix.lower()
    check_archive(path)
    if ext == ".pptx":
        blocks = _pptx_blocks(path)
    elif ext == ".docx":
        blocks = _docx_blocks(path)
    elif ext in {".md", ".txt"}:
        blocks = _text_blocks(path)
    else:
        raise UnsupportedFile(f"{path.name}: supported documents are .pptx, .docx, .md, .txt")
    return blocks[:MAX_BLOCKS]


def unread_parts(path: str | Path) -> list[str]:
    """What is in the file that `extract_document` doesn't read, in words. Numbers there can't be
    checked, and people should know that."""
    path = Path(path)
    ext = path.suffix.lower()
    check_archive(path)
    found: dict[str, list[int]] = {}
    if ext == ".pptx":
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE as T

        def walk(shapes, n: int) -> None:
            for s in shapes:
                if s.shape_type == T.GROUP:
                    walk(s.shapes, n)
                elif s.shape_type in (T.PICTURE, T.LINKED_PICTURE):
                    found.setdefault("picture", []).append(n)
                elif getattr(s, "has_chart", False) and s.has_chart:
                    found.setdefault("chart", []).append(n)
                elif s._element.tag.endswith("}graphicFrame") and not getattr(s, "has_table", False):
                    found.setdefault("diagram or embedded object", []).append(n)

        for i, slide in enumerate(Presentation(str(path)).slides, 1):
            walk(slide.shapes, i)
        out = []
        for what, slides in found.items():
            where = sorted(set(slides))
            out.append(f"{len(slides)} {_plural(what, len(slides))} ({'slide' if len(where) == 1 else 'slides'} {', '.join(map(str, where))})")
        return out
    if ext == ".docx":
        out = []
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            body = z.read("word/document.xml").decode("utf-8", "replace")
            for what, n in (
                ("picture", len(re.findall(r"<pic:pic[ >]", body))),
                ("chart", len(re.findall(r"<c:chart[ >]", body))),
                ("text box", len(re.findall(r"<wps:txbx[ >]", body))),
            ):
                if n:
                    out.append(f"{n} {_plural(what, n)}")
            for what, pat in (("headers and footers", r"word/(header|footer)\d*\.xml"), ("footnotes", r"word/(foot|end)notes\.xml")):
                if any(re.fullmatch(pat, n) and re.search(r"<w:t[ >][^<]*\d", z.read(n).decode("utf-8", "replace")) for n in names):
                    out.append(f"numbers in {what}")
        return out
    return []


def _plural(what: str, n: int) -> str:
    if n == 1:
        return what
    return {"text box": "text boxes", "diagram or embedded object": "diagrams or embedded objects"}.get(what, what + "s")


_TABLE_CELL = re.compile(r"^(?P<base>.* )r(?P<r>\d+)c(?P<c>\d+)$")


def with_headings(blocks: list[DocBlock]) -> dict[str, str]:
    """Each block's text; a table cell also gets its row and column headings, which explain it."""
    text = {b.locator: b.text for b in blocks}
    out = {}
    for b in blocks:
        t = _TABLE_CELL.match(b.locator)
        heads = [text.get(f"{t['base']}r{t['r']}c1", ""), text.get(f"{t['base']}r1c{t['c']}", "")] if t else []
        out[b.locator] = " | ".join(dict.fromkeys(h for h in [b.text, *heads] if h))
    return out
