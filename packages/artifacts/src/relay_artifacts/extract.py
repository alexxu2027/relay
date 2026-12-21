"""Read model, deck and write-up files into plain data. Read-only: inputs are never modified.

Spreadsheet cells keep two things separately:
- formula: the formula text, if the cell has one
- value: the value Excel last saved for the cell (for formulas, the cached result)
A formula cell with no saved result is marked cache_missing. Relay never recalculates
formulas itself, so a cached value is reported as "what the file says", not as verified.
"""

from __future__ import annotations

from dataclasses import dataclass, field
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
        for row in ws_f.iter_rows():
            row_label = ""
            for cell in row:
                raw = cell.value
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
                )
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
