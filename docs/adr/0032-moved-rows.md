# ADR 0032: Match rows, columns and sheets before comparing two versions of a model

Date: 2026-12-22. Status: accepted (built during the overnight review rounds).

## Problem

Versions were compared address by address: C7 with C7. After one inserted row, every cell below it
looked changed. Tried in Excel on a real model with 7,600 cells: two inserted rows on three sheets
gave 2,537 changes. Worse, the wrong old and new values were paired, so a target price that really
went from $62 to $51 was missed, and a correct net debt was flagged.

## Decision

`relay_artifacts/align.py` first finds where each old cell is now, then the comparison runs.

- Rows are matched by all their text, then by their label. Columns are matched by their heading. A sheet
  that is missing is matched with a new one that holds most of the same cells.
- Old formulas are rewritten the way Excel does it, so "=C5" that became "=C6" isn't a change.
- Each sheet keeps the plain comparison unless more cells agree after moving. So the result can't
  be worse than before on a sheet where nothing moved.
- The moves are stored with the check, so a cell's history can be followed, and a source a person
  confirmed goes with its cell.
- "May not be recalculated" is only said when no untouched formula has a new result. Excel
  recalculates everything at once, so one new result shows the file was recalculated.

## Limits

- Rows without any text are matched by their numbers or their place.
- A list with the same text on thousands of rows is compared address by address, to keep it quick.
- Whole-row and whole-column references (5:5, C:C) in formulas aren't rewritten. They show up as a
  changed formula.
- Checks made before this change keep their old results until the next version is uploaded.
