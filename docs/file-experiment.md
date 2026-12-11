# File experiment: can a chat AI open and save a project file through Relay?

This is step 1 of the shared-session plan. The question: can Claude on claude.ai (or another
chat AI) take a file from Relay, change it, and save it back as a new version with a reason,
with no downloading or uploading by hand? If it can, a teammate's AI sees the change and why
right away.

## What Relay offers the AI

- `open_file` returns a link to the exact file version, good for 15 minutes without signing
  in. If the AI can't reach links, it can ask for the file inline (base64, files up to 512 KB).
- `save_file` saves the edited copy as the next version. It needs a reason ("what changed and
  why") and the version the AI started from. It either takes the file inline (up to 512 KB) or
  hands back an upload link the AI's code tool sends the file to.
- If someone saved a newer version in the meantime, the save fails and nothing is stored.
- After a save, Relay runs the usual change check and tells the AI what changed and which
  other files still quote old numbers.
- The new version shows in the shared session as "<name>'s AI" with the reason.

## What to try (about 15 minutes)

1. Start the app on a tunnel and connect Claude (same as the solo test). Write access must
   be allowed on the consent page.
2. In a new chat: "Open Model.xlsx from Relay, change the revenue assumption to 400, and save
   it back with a reason." Approve the tool calls when asked.
3. Watch what Claude does and note it below. Then check the project page: is there a new
   version from "Alex's AI" with the reason, and the change check?

## What to record

| Question | Answer |
|---|---|
| Did Claude call `open_file`? | |
| Did its code tool fetch the download link, or did it fall back to inline content? | |
| If the link failed: what was the error (often "network access" or "domain not allowed")? | |
| Did it edit the file in its code tool, and keep formulas and formatting? | |
| Did it save with `save_file`, by upload link or inline? | |
| Was the reason clear to a teammate? | |
| Roughly how long did the whole thing take? | |

## Known unknowns

- Claude's code tool on claude.ai may block outside web addresses by default. Its settings
  can allow more domains (Settings, then the code execution or "network access" option). If
  the link fails, try once with the tunnel's domain allowed, and once with the inline route.
- Inline files go through the chat itself, which costs a lot of the AI's reading budget. A
  typical model file is 20 to 200 KB, which is fine for a test but not for big files.
- Spreadsheets edited with Python libraries (openpyxl) lose saved formula results until Excel
  recalculates. Relay's change check flags those cells as "possibly stale" rather than trusting
  them. Whether that is good enough is part of what this test tells us.

## Result, 2026-12-10 (owner with Claude on claude.ai, synthetic Sphere set)

It worked end to end. Asked to set FY2027 base EBITDA to 400 and save:

- Claude called `open_file`, edited a copy in its code tool and worked out the new target ($58).
- Before saving, it stopped and pointed out that 400 would undo Nacho's change from minutes
  earlier and go against his pending decision #3, and asked for a reason. This is the shared
  session working: it knew what the teammate did and why.
- After the owner gave a reason, it saved with `save_file`. Model.xlsx v3 appeared in the shared
  session as "Alex's AI" with the before/after cells (365 to 400, 51 to 58) and the reason.
- Formula results were right: the target cell carried 58, with no "possibly stale" flag.
- **Both directions went inline (base64).** The server saw no download or upload link use, so
  the links were either blocked in Claude's sandbox or not tried. Fine for a 6 KB test file;
  real models (hundreds of KB) need the link route. Next: retry with the tunnel domain allowed.

Problems found:

1. **The change check missed the deck and write-up.** It compares v3 only with v2, so it looks
   for $365m and $51. The documents still say $420m and $62 (from v1), so it reported "no
   document still quotes the old numbers", and open item #2 still says "should be $365m",
   which is now wrong. Claude noticed and listed the places itself. Fix: check documents for
   any earlier value of a changed cell, and update or replace the earlier check item.
2. **Decision #3 still shows "waiting on you"** although the save's reason says it replaces it.
   Belongs to step 2 (agree or discuss on AI saves, linking a save to the decision it changes).

Follow-up the same evening: with the tunnel domain added under Settings, Capabilities, "Allowed
websites" (default: "Standard download sites only"), Claude's code tool fetched the download
link (server log: one `GET /dl/...` 200) and the checksum matched v3. So the link route works,
but each user must allow Relay's domain once. A permanent Relay address (D2) makes that a
one-time step; the tunnel's address changes every run. The upload link is not yet tried live.
