"""relay-diff: compare two model versions and find stale numbers in documents.

Usage:
  relay-diff OLD.xlsx NEW.xlsx [--doc DECK.pptx] [--doc WRITEUP.docx] [--json]

Read-only. Nothing is uploaded and no file is changed.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .diff import diff_workbooks
from .extract import UnsupportedFile, extract_document, extract_workbook
from .stale import find_stale_references

KIND_WORDS = {
    "value_changed": "changed",
    "formula_changed": "formula changed",
    "added": "added",
    "removed": "removed",
    "possibly_stale": "may not be recalculated",
}


def _fmt(v) -> str:
    if v is None:
        return "(empty)"
    if isinstance(v, float):
        return f"{v:,.4f}".rstrip("0").rstrip(".")
    return str(v)


def run(old: Path, new: Path, docs: list[Path]) -> dict:
    a, b = extract_workbook(old), extract_workbook(new)
    changes = diff_workbooks(a, b)
    blocks = []
    for d in docs:
        blocks.extend(extract_document(d))
    stale = find_stale_references(changes, b, blocks)
    return {
        "old": str(old),
        "new": str(new),
        "documents": [str(d) for d in docs],
        "warnings": a.warnings + b.warnings,
        "changes": [asdict(c) for c in changes],
        "stale_references": [asdict(s) for s in stale],
    }


def print_report(result: dict, out=None) -> None:
    w = (out or sys.stdout).write
    w(f"Comparing {Path(result['old']).name} -> {Path(result['new']).name}\n\n")
    changes = result["changes"]
    w(f"{len(changes)} cell change(s)\n")
    for c in changes:
        label = f" ({c['label']})" if c["label"] else ""
        w(f"  {c['locator']}{label}: {KIND_WORDS[c['kind']]}  {_fmt(c['old_value'])} -> {_fmt(c['new_value'])}")
        if c["kind"] == "formula_changed":
            w(f"   [{c['old_formula']} -> {c['new_formula']}]")
        if c["flags"]:
            w(f"   flags: {', '.join(c['flags'])}")
        w("\n")
    stale = result["stale_references"]
    if result["documents"]:
        w(f"\n{len(stale)} place(s) in documents still quote old numbers\n")
        for s in stale:
            tag = "DEFINITE" if s["confidence"] == "definite" else "REVIEW  "
            w(f"  {tag} {s['document']} / {s['locator']}: \"{s['matched_text']}\" -> {s['suggested']}\n")
            w(f"           {s['reason']}\n")
            w(f"           ...{s['snippet']}\n")
    for warn in result["warnings"]:
        w(f"\nNote: {warn}\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="relay-diff", description=__doc__.split("\n\n")[0])
    p.add_argument("old", type=Path)
    p.add_argument("new", type=Path)
    p.add_argument("--doc", type=Path, action="append", default=[], help="deck, write-up or notes to check")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = p.parse_args(argv)
    try:
        result = run(args.old, args.new, args.doc)
    except (UnsupportedFile, FileNotFoundError) as exc:
        print(f"relay-diff: {exc}", file=sys.stderr)
        return 2
    if args.json:
        json.dump(result, sys.stdout, indent=2, default=str)
        sys.stdout.write("\n")
    else:
        print_report(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
