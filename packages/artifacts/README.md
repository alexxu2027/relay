# relay-artifacts: the change tracker

Plain code, no AI. It reads files and never changes them.

- **Compares two versions of a spreadsheet** cell by cell: values changed, formulas changed, cells added or removed. Formatting is ignored.
- **Flags formula results it can't trust.** A formula with no saved result is marked `cache_missing`. A formula whose inputs changed but whose saved result didn't is marked `possibly_stale`, meaning the file was probably saved without recalculating. Relay never recalculates formulas itself.
- **Finds old numbers in decks and write-ups.** It handles unit variants ($420m, $420 million, $420,000,000). It skips text about a different year, and it doesn't confuse 62% with $62. When the same number is still current elsewhere in the model and the text gives no year, it marks the hit **review** rather than **definite**.

```powershell
uv run relay-diff Model_old.xlsx Model_new.xlsx --doc Deck.pptx --doc Writeup.docx
uv run relay-diff Model_old.xlsx Model_new.xlsx --json
uv run python -m relay_artifacts.synthetic out_dir   # writes the synthetic test files
```

Supported files: .xlsx and .xlsm (macros ignored and never run), .pptx (titles, text boxes, tables, speaker notes, grouped shapes), .docx (paragraphs, tables), .md and .txt.

## Known limits

- Units and years come from the row label, the nearest text to the left of a number, such as "FY2027 base EBITDA ($m)". Models without row labels get fewer matches.
- Named ranges and references to other workbooks are not followed when checking for unrecalculated formulas.
- Numbers inside pictures and embedded objects are not read. `list_pictures` finds the pictures, and `picture_blocks` takes in what somebody else read from them.
- Matching is by number and units, not meaning. A "review" result needs a person.
