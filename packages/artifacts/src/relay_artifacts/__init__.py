"""Relay change tracker. Deterministic: no AI, no network, never modifies input files."""

from .diff import CellChange, diff_workbooks
from .extract import DocBlock, WorkbookCells, extract_document, extract_workbook
from .stale import StaleReference, find_stale_references

__all__ = [
    "CellChange",
    "DocBlock",
    "StaleReference",
    "WorkbookCells",
    "diff_workbooks",
    "extract_document",
    "extract_workbook",
    "find_stale_references",
]
