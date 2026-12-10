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
