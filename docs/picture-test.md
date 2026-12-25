# Picture test: does a real AI read charts correctly through Relay?

About 10 minutes, one person, with real Claude. Relay can't tell whether an AI read a picture correctly (ADR 0033), so this compares what it read with a list of right answers.

## Set up

1. `uv run --with matplotlib python scripts/make_picture_test_files.py var/picture-test/live` makes a model in two versions, a write-up with five charts as pictures, and `answers.json`. The numbers are random each time.
2. On a throwaway copy of Relay, make a project. Upload `Model v1.xlsx` as `Model.xlsx`, then `Write-up.docx`, then `Model v2.xlsx` as the new version of `Model.xlsx`.
3. Connect Claude to that project and allow changes.

## Run

In a new chat: "In Relay, read the pictures in Write-up.docx and tell me which numbers are out of date."

Pass means:
- It opens all five pictures without being asked again.
- Every printed number matches `answers.json`, and none is made up.
- It names the three out-of-date numbers, and says a person should look.
- For the chart whose bars have no numbers, it says so and doesn't estimate.

## Results

| Date | Who read them | Printed numbers right | Made up | Old numbers found | Notes |
|---|---|---|---|---|---|
| 2026-12-24 | Claude Code (Opus 5.6), one picture at a time | 46 of 46 | 0 | 3 of 3 | A rehearsal: it had written the test, but not seen the numbers. One table number was marked "check" because it happened to equal a number in the model. |
| 2026-12-24 | A second AI told only the user's question, charts shrunk, blurred and tilted | 46 of 46 | 0 | 3 of 3 | Did all five without being told how. |
| | Claude on the web | | | | |

Clean charts are the easy case. Try a real deck next.
