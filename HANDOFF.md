# Handoff

Read this first. Update it last. Applies to any person or AI working on this repo.

## Current state (2026-12-10)

- **Milestone 1, step 1 (connection test): built, not yet run live.**
  - `experiments/connection-test/` holds an MCP server with synthetic data and five tools. It has 25 automated tests, all passing (`uv run pytest`): 15 domain tests and 7 HTTP tests (one parametrized test runs 4 cases).
  - `docs/connection-test-checklist.md` is the live test script for the two pilot users.
  - `scripts/start-live-test.ps1` starts a temporary tunnel plus the server. A dry run on 2026-12-01 passed through the public tunnel using `scripts/smoke_client.py`: tools listed, read, write, write visible, wrong URL refused with 404. Shutdown was verified too: the tunnel was closed, the URL was dead and the port was free.
  - CI runs the test suite on GitHub on every push. The first run passed.
  - **No real AI app has connected yet.** That is the live test.
- **Build plan for the remaining no-human-testing work:** `docs/build-plan-m1.md` (chunks C0 to C7).
- **C1 change tracker: done.** `packages/artifacts`. It has 24 tests passing on generated synthetic files. On the synthetic Sphere set it finds exactly the 5 definite stale references, sends 2 ambiguous ones to review, and raises no false alarms. CLI: `uv run relay-diff`.
- **C2 app core: done.** `apps/api`: FastAPI, PostgreSQL and Alembic, with 40 tests passing against a real database.
  - Login and accounts: simple email/password login, sessions, and project-scoped access tokens (read-only unless writes are allowed; revocable).
  - Collaboration: projects, single-use expiring invite links, owner/editor/viewer roles.
  - Files: immutable file versions with stale-upload conflicts, plus editing claims.
  - Project log: drafts, accept/reject with conflict detection, idempotent writes, an event feed, and a context brief with receipts.
  - Web pages: sign up, projects, project page and invite page.
  - Tests cover: outsiders and fake IDs get identical 404s; viewers and tokens can't do what they shouldn't; revoked tokens stop at once; concurrent reviews produce one success and one 409; no foreign content leaks; CSRF; HTML escaping; open-redirect blocking.
- **C3 upload-time change checks: done.** `apps/api/src/relay_api/analysis.py`.
  - Uploading a new model version compares it with the previous one, checks the current deck and write-up, stores the result on the version, and opens one log item listing every stale place. Uploading a document checks it against the latest model change.
  - An unreadable file still uploads; its analysis is marked failed.
  - 70 tests in total pass locally, and CI passes with PostgreSQL.
- **C4 real connector: done.** `apps/api/src/relay_api/mcp_server.py` serves MCP at `/mcp` on the app.
  - Tools: list_projects, get_project_context, get_changes_since, get_file_changes, get_artifact_excerpt, publish_finding (always a draft), claim_editing.
  - Auth: a project-scoped access token as a Bearer header. Login sessions are refused.
  - 11 tests use a real MCP client against a running server. They cover the key milestone check (Alice's AI sees Bob's model change and the stale deck numbers), read-only tokens, foreign projects, revocation taking effect immediately, and idempotent drafts.
  - Not yet verified live with Claude (ISSUES U6).
- Fixed along the way: added `app.state.transaction()`. Code outside FastAPI dependencies must use it; returning out of a `for db in db_scope()` loop skips the commit.
- **C5 folder helper: done.** `apps/sync` (`relay-sync`) does two-way folder sync and never overwrites.
  - Conflict copies are kept and nothing uploads until the conflict is resolved. An upload race becomes a conflict.
  - Files open in Office are not replaced; the helper waits and says so.
  - Editing warnings and change-check summaries are shown.
  - 12 tests with two simulated people and folders against a running server; 93 tests in total.
- **C6 connector OAuth: done.** `apps/api/src/relay_api/oauth.py` plus a consent page.
  - Hosts can register themselves, send the user to sign in and pick one project, then exchange a PKCE code for a 1-hour token and a rotating refresh token.
  - Static access tokens from the project page still work too.
  - 11 OAuth tests, including reused codes, wrong PKCE, another client's code, someone else's project, deny, viewer read-only, and refresh rotation.
  - 104 tests in total.
  - New open items: ISSUES U7 (SDK revoke quirk) and U8 (cleanup).
- **C7 hosting recommendation: written** (`docs/hosting-recommendation.md`). Nothing is set up.
  - For the pilot: run on the owner's desktop behind a stable free tunnel.
  - Later: an always-on VM with Neon and R2, which needs an S3 storage backend first.
  - Awaiting the owner's decision (ISSUES D2).

- **Fixed after C6:** API responses used to be sent before the database commit, so a collaborator reading immediately could miss a write. CI on Linux caught it. All routes now use `Depends(get_db, scope="function")`, with a regression test. 105 tests pass and CI is green.

## Scale-up work beyond two people (started 2026-12-02)

Plan: `docs/build-plan-scale.md` (S1 to S7, approved by the owner with S6 workspaces in). Settings: `docs/configuration.md`.

- **S1 cloud file storage: done.** `apps/api/src/relay_api/storage.py` has `LocalStorage` and `S3Storage` behind one interface, picked by `RELAY_STORAGE`. Keys must match content; every read re-checks the hash. Missing objects give `500 file_unavailable`, damaged or unreachable storage gives `503 storage_unavailable`, and `/ready` checks storage. Tests run the same suite on both backends, with S3 against `moto` as a real local HTTP server (dev only, no Docker). The whole app is also exercised on S3. 152 tests pass.
- **S2 cleanup job: done.** `relay_api/maintenance.py` deletes dead short-lived rows with grace periods (listed in `docs/configuration.md`) and never touches history. It runs every `RELAY_CLEANUP_MINUTES` in a background thread started with the app (failures are logged, not fatal), or by hand with `uv run relay-admin cleanup [--dry-run]`. Tests pin exact cutoffs, live-row safety, the access-token-with-live-refresh-token case, dry run, repeat runs and timer failure. Resolves ISSUES U8.
- **S3 rate limits and quotas: done.** `relay_api/ratelimit.py` plus a middleware in `main.py`. Token-bucket limits per address for login, sign-up and OAuth; per login or token for uploads and everything else; and a looser per-address cap. A 5-failure email lock refuses even the right password for 15 minutes and words real and unknown emails identically. Per-project storage quota and a per-person project cap are checked inside the locked transaction, and concurrency tests confirm they hold. The table of limits is in `docs/configuration.md`. The shared test fixture turns limits off; `test_limits.py` turns them on with a fake clock. 195 tests pass.
  - Accepted limits: the counters are in memory (per process, reset on restart). The email lock can be used to lock someone out for 15 minutes on purpose (ISSUES L4).
- **S4 backups and restore: done.** `relay_api/backup.py` and `relay-admin backup | verify-backup | restore`. It uses its own format (JSON lines per table plus stored files plus a manifest of hashes) rather than pg_dump, because pg_dump must match the server version and doesn't cover files. Rows are read in one consistent snapshot. Restore checks everything before writing, refuses a non-empty database unless told to wipe, creates the schema at the backup's version, and resets auto-numbering. Tests: an exact round trip of a realistic project (non-ASCII, JSON fields, OAuth rows) and the app working afterwards (logins, downloads, version and log numbering, old tokens, idempotent replays); 11 kinds of damaged or mismatched backup each refused with nothing written; backups taken during constant uploads are always consistent; local-to-S3 restore. 214 tests pass.
- **S5 monitoring basics: done.** `relay_api/monitoring.py`. One log line per request (text or JSON) with no headers, cookies, query strings or bodies, and SQL errors hide their values. Unexpected crashes return a clean `500 internal` with a request id that matches the logged trace. `/ready` names which of database or storage failed. `/v1/admin/stats` is hidden unless `RELAY_ADMIN_TOKEN` is set and sent. Tests plant a secret in a bearer header, a cookie, the query string, a password and a file, then check that none of them appears in any log record. 227 tests pass.
- **S6 workspaces: done.** New tables `workspaces`, `workspace_members` and `workspace_invites`; every project now has a `workspace_id`. The migration `a6c1d2e3f4b5` gives each existing user a personal workspace and moves their projects into it, so nobody's access changes (tested on a populated pre-S6 database, downgrade included).
  - Rules, all in `services.effective_role` and `_membership`: workspace owners and admins act as project owner on every project in the workspace. Members see project names only. Access tokens stay scoped to one project. Project invite links still let outside guests in.
  - Removing someone from a workspace takes them off its projects and revokes their access tokens, OAuth grants and editing markers there, in one transaction. Their other projects are untouched. Demoting an admin revokes tokens only for projects they can no longer open.
  - A workspace and a project each always keep at least one owner. Concurrent step-downs are tested: exactly one wins.
  - Admins can remove members and invite members, but only owners manage owners and admins.
  - New: project owners can add workspace members directly, change project roles and remove members, and anyone can leave.
  - Pages: workspaces on the home page, a workspace page (people, roles, invite link, rename) and a Members section on the project page. The MCP `list_projects` now includes the workspace name.
  - OAuth refresh uses the same access rule (a workspace admin can connect; after demotion, refresh fails).
  - 250 tests pass.
- **S7 security review: done.** I reviewed every change since `adb7ad5` against the checklist in the plan. Checked and fine: access checks and outsider 404s on every new route, CSRF on every new form, HTML escaping, secrets in logs, storage and backup paths, and the rate-limited doors (the OAuth paths match the real routes). Three real problems were fixed, each with a regression test that fails on the old code:
  1. Race: a write could check the person's role, wait for a lock held by their removal or demotion, and then go through after access ended. Access checks on writes now lock first (workspace, then project, the same order as removal, so no deadlock) and read the role after. ADR 0024.
  2. Cleanup didn't cover the new workspace invites.
  3. A guest who owns a project could guess user ids to find out who is in its workspace.
  - ADRs 0020 to 0024 were written, ADR 0018 was updated, and the accepted limits are ISSUES L4 to L8.
  - 257 tests pass.
- **Scale-up work S1 to S7 is complete.** Still not tested with real people or a real host; see "Next (needs people)".

## 2026-12-06

- **License:** MIT, chosen by the owner for now (`LICENSE`). Closes ISSUES D1.
- **U7 fixed:** `/revoke` no longer needs a `client_secret` field from public clients. The SDK still has the bug upstream, so we patch its request model at startup (`mcp_server._allow_revoke_without_secret`). 258 tests pass.

- **Full-app dry run through a public tunnel: passed 14 of 14** (2026-12-07, throwaway database `relay_dryrun`, synthetic files only). New scripts:
  - `scripts/start-app-tunnel.ps1` runs the real app behind a temporary Cloudflare tunnel, with HTTPS cookies, proxy addresses and the public base URL set. `-Database relay_dryrun -Fresh` uses a throwaway database. This is also what to use for a solo Claude test or the pilot session until hosting is decided.
  - `scripts/app_smoke.py <public url>` drives everything over HTTPS: health, sign-up and login, the web login's Secure cookie, invites, uploads with change checks, the connector with a header token (Alice's AI sees Bob's change and the stale deck), read-only and outsider tokens, Origin checks, OAuth discovery, consent, exchange, refresh and revoke, and relay-sync on two folders.
  - Found along the way: PowerShell 5.1 treated psql notices and uvicorn's stderr logging as errors; the launcher now relies on exit codes. A replayed `publish_finding` returns the same draft with `"replayed": true` added (by design).
  - Shutdown checked: the tunnel process was gone, port 8000 was free and the public URL returned 530.
  - Still not proven: that Claude itself completes "Sign in" or the header-token setup (U4, U6). The smoke test plays the host's part with the MCP SDK.

## 2026-12-10: solo test with real Claude, then wording fixes

- **Real Claude connected and worked.** The owner added `<tunnel>/mcp` as a custom connector on claude.ai and clicked Connect. Discovery, automatic registration, our consent page and the token exchange all went through. Claude then read the project and published a draft finding that the owner accepted on the project page. This settles most of U4 and U6 and part of U1 (details in `docs/ISSUES.md`).
  - Setup: throwaway database `relay_dryrun`, synthetic Sphere set uploaded by a stand-in teammate account "Nacho (test)" that joined through the owner's invite link (script kept out of the repo; it signs up, accepts the invite and uploads deck, write-up, model v1 and v2).
  - Claude's answer was good: it named the v2 change, listed the stale places, and correctly said slides 5 and 6 ($420m with no year) need a person because $420m is still right for FY2028.
  - The first run was stopped by Claude Code when the PC ran low on memory (an Astrolabe job was using about 18 GB). Restarted after that job finished. Tunnel shutdown was checked afterwards: no cloudflared or app process, public URL returned 530.
  - New items: U9 (one harmless 400 at the start of each connector session), D4 (people can accept their own AI's drafts). The pilot checklist now warns about Claude's "unvetted connector" prompt.
- **Wording fixes from what the owner saw** (259 tests pass, plus 25 in the connection test):
  - Change-check items name slide parts people can find: "slide 2 speaker notes", "slide 6 table row 2, column 2", and merge identical lines with a count. Before, slide 2's body and notes printed as two identical lines.
  - File summaries split the counts the way the open item does: "5 place(s) in documents to update, 2 to check" instead of "7 place(s)".
  - The connector instructions tell the AI to cite items by number and files by name and version, and not to mention revision numbers. The brief no longer puts a revision on each item and marks connector items "via AI connector".
  - Project page: times show as readable local time (`<time>` plus a small script; readable UTC without it), sources read "on the web", "from the folder helper", "from an AI connector", "by the automatic check", and the "r7"-style revision numbers are gone. Log items written through a connector say "via AI connector" under the author.

## 2026-12-10: Workbench UI (mock A) replaces the old project page

The owner's vision: working in Relay should feel like everyone, and every AI, is in the same session. He picked mock A ("Workbench") from the mocks canvas (https://claude.ai/artifact/DmEzUekTE4iREAqN451bko, private to the owner) to build and test with; the look gets polished later.

- **Layout** (`templates/project.html`, data from the new `relay_api/workbench.py`):
  - Left: views, files with "out of date" or "editing" badges, people with when their AI last read the project.
  - Middle, one of three views (`?view=`):
    - **Shared session** (default): a timeline of everything people and their AIs did. It shows new versions with their changed cells and the uploader's reason, Relay's change checks, notes, decisions with Agree or Decline, and "X's AI caught up" lines from connector reads.
    - **Decisions and notes:** the log.
    - **People and setup:** connecting an AI, people and invites, access tokens tucked under "Advanced", and the brief.
  - Right: the selected file (`?file=`), with tabs for changes, the out-of-date checklist and versions, plus download, "I'm editing this" and upload. The upload asks "What changed, and why?".
- **New behavior:**
  - **Notes:** the box under the session posts a note, which is a new log kind `note` (migration `b7d3e9f1c2a4`). Notes are accepted at once, people-only (AI tokens get 403) and listed in the brief under "Recent notes from people". `/decision ...`, `/question ...` and `/finding ...` create those items instead.
  - **Ticking stale places:** each stale place can be ticked as fixed (`services.tick_stale_place`, stored in the item's `source.done`). When every place is ticked the item closes itself, and unticking one reopens it.
  - **Live updates:** the page polls `/p/{id}/live` every 4 seconds and swaps the three panes in place when something changes. It never swaps a pane you're typing in or one with an open form. The live stamp counts only connector reads, so people viewing the setup page don't cause refreshes.
  - **Staying in place:** after any form, you land back on the same view, file and tab, using the same-site Referer only.
- **Checked:**
  - **Tests:** 269 pass, including 10 new ones in `tests/test_workbench.py`.
  - **Screenshots:** headless Chrome at 1440px, light and dark mode, on a local server seeded with the synthetic Sphere story. That's how I found and fixed two clashes with old page styles (`.row` and `main`) and a cramped check summary.
- **Not checked:**
  - A real phone: headless Chrome won't go below about 485px wide.
  - Live updates between two real browsers.
- **Old project page:** gone. Its forms and routes still exist and are used by the new page.

## 2026-12-10: Step 1 of the shared-session plan: files through the connector

The question: can a chat AI open a project file, change it and save it back with a reason, so a
teammate's AI sees the change and why with no forwarding? The code side is built; the live try
with real Claude is next (`docs/file-experiment.md`).

- **New connector tools** (`mcp_server.py`):
  - `open_file`: file metadata plus a 15-minute download link. It can also give the file inline
    as base64 (up to 512 KB) for AIs that can't reach links.
  - `save_file`: needs `based_on_version` and a reason. It takes the file inline, or returns a
    15-minute upload link the AI's code tool POSTs to (raw body or multipart). The save is a real
    new version from "<name>'s AI" with the reason as its note, and the change check runs. A stale
    base fails with the usual conflict and stores nothing. Needs write access (read-only tokens
    are refused).
  - The connector instructions now describe the open, edit, save-with-reason loop.
- **Links** (`filelinks.py`, routes `/dl/<link>` and `/ul/<link>`): signed with
  `RELAY_LINK_SECRET` (random per start if unset), expire after 15 minutes, and name the
  connector token that asked. Every use re-checks that token and the person's access, so
  revoking a token kills its links. An upload link is tied to one file, base version and reason.
  Uploads through links count toward the upload rate limit.
- **Decision I made (yours to change):** AI saves are real versions, not drafts, because
  versions are never overwritten and the older one stays one click away. Step 2 adds "agree or
  discuss" on AI saves.
- **Checked:** 8 new tests in `test_connector.py` (link works and matches the bytes, inline
  content, tampered, wrong-kind and expired links refused, revoke kills links, Bob's AI saves and
  Alice's AI and the timeline see it with the reason, stale base refused by link and inline, no
  write access or no reason refused, new file). 277 tests pass.
- **Not checked:** anything with real Claude. Whether claude.ai's code tool can reach the tunnel
  address is the main unknown.

## 2026-12-10: File experiment run live; change check now catches documents several versions behind

- **Live file test with real Claude passed** (details in `docs/file-experiment.md`): Claude opened Model.xlsx, edited it, warned that the edit undid Nacho's change, and saved v3 with a reason; the shared session showed it as "Alex's AI". Inline route works with no setup. The download link works once Relay's domain is added under Claude's Settings, Capabilities, Allowed websites.
- **Fixed: the check missed documents that lag several versions.** A model upload used to compare only with the previous version. Now (`analysis._earlier_values`) it looks for any earlier value of a changed cell (up to 20 versions back), so a deck still quoting v1 is caught when v3 lands. A value that comes back (420, 365, 420) counts as current. Document uploads use the same rule.
- **Older checklists are replaced, not left wrong.** When a new model check runs, open checklists for that model close with "replaced by #N" (or "nothing left to update"). Ticks don't carry over on purpose: a tick meant "changed to the number current then", which may itself be out of date.

## 2026-12-10: Step 2: agree or discuss on AI saves; the "why" reaches other AIs

- **Agree:** a saved version from someone's AI shows Agree (for teammates, not the person whose AI saved it, and never for an AI token) and "waiting on teammates" until then. `services.agree_version`, route `POST /p/{id}/files/{artifact}/v/{n}/agree`, stored in the new `artifact_versions.review` JSON column (migration `c3f8a1d6e2b9`). AI saves count in "waiting on you".
- **Discuss:** a Discuss box on the card posts a note about that version (`source.about`); it shows in the timeline as "on Model.xlsx v3" and in the brief like any note.
- **Replaces:** `save_file` takes `replaces: [item numbers]`, checked before anything is saved. The draft shows "challenged by Model.xlsx v3". When a teammate agrees with the save, those drafts are set aside (rejected, reason "Replaced by Model.xlsx v3"), because a person chose the new version.
- **The why reaches other AIs:** the brief's file lines now read `Model.xlsx v3, saved by Bob's AI at ... Why: "..." No teammate has agreed yet. Says it replaces #3`, and replaced drafts carry a note. ("uploaded by" became "saved by".)
- 284 tests pass (5 new in `test_connector.py`), plus 25 in the connection-test experiment.

## 2026-12-11: Scorecard (round 0 of "make it better" runs)

- Alex set the goals: fewer tab switches and clicks, no dual inputs, no unchecked overwriting, plain words for people with detail for the AI (a balance), clear catch-up and next steps, finding out-of-date numbers. "Any AI" is shelved. Plan and how a run works: `docs/scorecard/README.md`.
- Built: `apps/api/tests/scorecard/` (scripted loops W1 and W2, 8 race scenarios, page wording check, 3 catch-up scenarios with answer keys, a big-project brief check, 25 planted-number cases). They run with the normal tests; any score worse than `docs/scorecard/baseline.json` fails. `uv run python scripts/scorecard.py [--save]` prints the table and saves a new baseline plus a line in `docs/scorecard/log.md`.
- **Round 0 baseline: 51 points from all targets.** Biggest gaps: catch-up misses 13 facts (the brief doesn't say what changed in the model, has no next step, hides drafts by default, doesn't mark what's new since you last looked); W1 needs 12 page clicks, 7 of which tell Relay what it already knows (checklist places the saved deck already fixed, and the same places asked twice on two checklists); 6 of 8 races leave the second person untold (a refused save doesn't say who saved or why).
- Noticed, not yet scored: the people panel says "AI not connected yet" for Bob right after Bob's AI saved; a saved model whose formulas weren't recalculated shows the target as "(empty)".
- Next: the improvement rounds, at most 5 per run, after Alex says go.

## 2026-12-11: Improvement run 1 (Alex said go: rounds, then D4)

- **Round 1, catch-up brief** (1c474f6, 2f5c471): the brief lists a spreadsheet's cell changes under its file line, has a "Waiting on <name>" section (teammates' AI saves to agree with, teammates' drafts, out-of-date places) ending in one suggested next step, names the drafts a save replaces, and titles the event list "New since you or your AI last looked" when there is a previous receipt. Teammates' drafts now appear in the default brief, but only as "Waiting on you: draft ..." lines. Catch-up misses 13 to 2.
  - My slip: the first round 1 commit was pushed with one failing test (`test_project_flow`, which expected drafts hidden). Fixed in 2f5c471 within minutes; commits now wait on a clean full run.
- **Round 2, Relay ticks what its files already show**: when a document is saved, every open checklist place in it whose old number is gone is ticked by Relay (`services.auto_tick_places`, event "Deck.pptx v2 saved: 3 places on #1 now fixed"; `source.auto_done` records which). A document's own check no longer opens a second checklist for places already listed (`source.keys` limits an item to its new places; this also stops a document's item from listing other spreadsheets' places). The brief shows only unfixed places, plus "(n already fixed.)". W1 page clicks 12 to 5, told twice 7 to 0, catch-up 2 to 0. Distance 40 to 24.
- **Round 3, the second person is always told**:
  - A refused save says who saved which version, when, their reason, and what to do: "Nothing was saved: Bob's AI saved Model.xlsx v2 at 00:41 UTC, after the v1 you started from. Their reason: ... Open v2, redo your change on it, and save again."
  - A stale Agree/Decline says who got there first ("Bob already agreed with #1 while you had it open...").
  - A tick on a checklist that was replaced moves to the newer checklist if the place is still listed there, and says so.
  - Agreeing with an older version notes the newer one; agreeing with a draft that an unagreed save says it replaces notes the save.
  - Page actions can now return their own message instead of "Saved." (`web._post` uses `result["message"]`).
  - `publish_finding` and `claim_editing` return a plain `message`; the editing conflict shows "since 00:41 UTC" instead of a machine timestamp.
  - "place(s)", "change(s)", "result(s)" became proper plurals.
  - Races lost 2 to 0, races unclear 6 to 0, plain-message gaps 2 to 0, page jargon 4 to 0.
- **D4 built**: a person can Confirm their own AI's save (`review.own`, event "artifact.version.confirmed", `confirmed_by_saver` in file data, "(Bob confirmed it)" in the brief). It still waits for a teammate and doesn't set aside drafts. Your own manual upload still needs a teammate.
- **Round 4, tick from chat** (Alex said go on rounds 4 and 5): new connector tool `mark_places_checked(project_id, item_number, places)`; `get_project_context` items carry `open_places` with a `key` and `needs_a_person`. `tick_stale_place` accepts a person's AI with write access (shown as "Alice's AI fixed ..."). Agreeing with a save stays person-only on the page, because the PRD says only a human reviewer accepts material changes in the MVP (open question for Alex, ISSUES D5). W1 page clicks 5 to 1.
- **Round 5, number detection** (`packages/artifacts`): counts labelled "(m)" etc. now carry their scale, like dollar amounts ("75m diluted shares" matches "Diluted shares (m)"). A number with no units only counts when the text names what the row is about (`numbers.label_words`, `mentions_topic`; "shares" also matches "share count"), so "75 investors" is no longer flagged and "Base EBITDA of 420" goes to a person to check. "1,650" written out without units is treated as unit-less. Seven new cases were added to the answer key after the fix, as a check it wasn't just tuned to the test; all 32 pass. Missed 2 to 0, false alarms 1 to 0.
- **The last 3 points** (Alex: "take care of those 3 points"; D5 decided yes):
  - D5: new connector tool `agree_with_save(project_id, file, version)`. A person's AI with write access may agree for them, only after they say so in chat (tool text and INSTRUCTIONS say never on its own judgment). The agreement records `via: "connector"` and shows everywhere as through their AI: "Alice agreed with Model.xlsx v2 through their AI" (event), "Agreed by Alice (through their AI)" (brief), "agreed by Alice through their AI" (page pill), `agreed_through_ai` in file data. A read-only connection still can't agree. W1 trips 1 to 0, clicks 1 to 0.
  - A refused save now hands back the newer file (up to 512 KB) as a second text part of the refusal (`{"latest": {file, version, reason_given, content_base64}}`), so the AI redoes its edit without calling open_file again. Larger files still get the old message pointing to open_file. W2 steps 6 to 5.
  - Scorecard distance 3 to 0: every score is on its target. 294 tests pass.

## 2026-12-21: Security pass (334 tests)

- **Prompt-injection guard** (ADR 0025): `relay_api/guard.py` and `relay_artifacts/safety.py`.
- **Fixed:** the Connect page showed an app's first registered address instead of the one receiving access; notes with line breaks could forge sections of the AI brief; the rate limiter trusted a made-up `X-Forwarded-For` entry; request bodies had no overall size limit; Office files had no unpacked-size or XML-entity limit. The Connect page also now says what write access really allows.
- **Added:** Content-Security-Policy and no framing on pages, HSTS and hidden API docs on https, `RELAY_SIGNUP=invite`.
- Tests: `test_guard.py`, `test_safety.py`. Still open: ISSUES S1 to S6.
- Tailscale is installed on the desktop, signed in, and allowed to use Funnel.

## 2026-12-21 (later): Ready for the pilot, except the sign-in

- **`scripts/start-relay.ps1`** runs Relay at its permanent Tailscale address with invite-only sign-up and a fixed link secret. `-Local` serves this PC only. The first account needs no invite, so public mode refuses to start until one exists: run `-Local` and sign up first. Verified 2026-12-21: `-Local`, refusal while Tailscale is signed out, and public mode at `https://relay.tail600432.ts.net` (pages load over HTTPS, strangers can't sign up, `/mcp` needs a login, and Funnel passes on the visitor's real address and drops a made-up `X-Forwarded-For`). These checks ran from the desktop through Funnel's public address. Not yet opened from another device, and Claude has not yet connected to it.
- **`scripts/schedule-backup.ps1`** set up a daily task on the desktop (13:00, newest 14 kept, `%USERPROFILE%\Relay backups`). It uses the new `relay-admin backup-daily`, which checks each backup before removing old ones. Same disk as Relay: no protection from a dead disk.
- **Guard test with real Claude:** `docs/guard-test.md`, files from `scripts/make_guard_test_files.py`. Not run yet.
- **Pilot:** `docs/pilot-guide.md` (for the teammate) and `docs/pilot-session.md` (for the host).
- Pages clicked through in Chrome under the new page rules: login, warnings, posting, live refresh, invite, copy brief, connect. That found one gap, now fixed: the brief people copy for an unconnected AI had no guard label or warning.

## 2026-12-22: self-check of the running app

Used the live site in the owner's Chrome, and a throwaway local copy for rough input, two people at once and a connector (130 checks). Fixed, with tests in `tests/test_selfcheck.py` (344 tests pass):

- Every form dropped you back on the shared session with another file selected. `Referrer-Policy: no-referrer` kept real browsers from sending the address `_return_to` needs; it is now `same-origin`.
- A pane in use (typing, or a form open) skipped a live update and never caught up. It now catches up when you finish.
- "Saved at 00:09 UTC" showed the server's local time. Now really UTC.
- `model.xlsx` and `Model.xlsx` could both exist, and an AI's save could then go to the wrong one. Names now match without regard to capitals.
- Odd input (NUL characters, huge numbers) crashed, and connector errors showed SQL. Both now give a plain message.
- People saw raw JSON or bare text for errors. Browsers now get a normal page; programs still get JSON.

Not checked: a phone, a second real device, and real Claude at the permanent address.

## 2026-12-22 (later): four-step build, approved by Alex

**Step 1, rename, archive, delete: done.** `lifecycle.py`, migration `d4b9e2a7c5f1`, ADR 0026, `tests/test_lifecycle.py`. Clicked through in Chrome on a throwaway copy, which showed a counting mistake, now fixed: the file panel counted places from closed checklists again. 367 tests pass.

**Step 2, "Where did this number come from?": done.** `relay_artifacts/trace.py` (matching), `relay_api/provenance.py`, migration `e7a3c5d9f2b4`, ADR 0027, `tests/test_trace.py`, `tests/test_provenance.py`. A Numbers tab on each document, and a read-only AI tool `trace_numbers`. The out-of-date check got better with it: it now understands percent cells (Excel stores 12% as 0.12), periods in column headings, a unit stated once per sheet, and rounded numbers ($51 for 50.97, always "check this one"). It no longer reads dates as amounts, and an old number with nothing around it to say what it is counts as "check", not "out of date". Tuned on one real three-statement model and its 20-slide deck (not in the repo): of 801 numbers, 392 matched, 149 to check, 260 with no match; about 25 matches were looked at by eye, not all of them. 416 tests pass.

Also fixed: a checklist that was only closed or replaced said "all fixed".

**Step 3, "Ready to send" check: done.** `readiness.py`, migration `f1b6d8e4a3c7`, ADR 0028, `tests/test_readiness.py`, AI tool `check_ready_to_send`. 425 tests pass.

**Step 4, phones: done, except a real phone.** Under 680 pixels the project page shows one pane at a time (Files and people, Session, the open file) with a bar at the top. Walked through as an imitation iPhone (headless Chrome, 390 pixels, touch): open an invite, sign up, join, read, post, open files, see a number's source, run the ready check, agree. Nothing sticks out sideways, no field makes the page zoom. The desktop pages were compared by picture before and after and are the same. `tests/test_phone.py`. 428 tests pass.

Not checked: a real phone (Safari behaves differently from Chrome in places), and uploading from one.

## 2026-12-22 (overnight): account safety, start with Windows, ChatGPT

Alex said go on these; the second, encrypted backup is shelved.

**Start with Windows: done.** `scripts/autostart-relay.ps1` sets up a scheduled task named "Relay" for the signed-in user, which runs `keep-relay-running.ps1`; that starts Relay again whenever it stops. Also `-Restart` (after a code change), `-Stop` and `-Remove`. Log: `var/logs/relay.log`. Checked: killed the app and it was back in 29 seconds; stop leaves nothing running and closes the public address. Not checked: an actual Windows restart.

**Dependency checks: done.** `.github/workflows/dependencies.yml`, on every push and every Monday. Its first run found one Pillow notice that doesn't affect Relay (ISSUES S8).

**Account safety: done.** `accounts.py`, `totp.py`, `qr.py`, `mailer.py`, migration `a8c4e1f7b2d9`, ADR 0029, `tests/test_accounts.py`. New account page at `/account`: two-step sign-in, recovery codes, change password. Password reset and email checks work with a stand-in; email is off until Alex picks a mail service (see `docs/configuration.md`).

**Separate file reader: done.** `relay_artifacts/worker.py`, `relay_api/reader.py`, ADR 0030, `tests/test_reader.py` (includes break-out attempts). Same results as before on the real Sphere files. Array formulas and data tables in spreadsheets are now read as formulas.

**ChatGPT: built, not tried live.** ADR 0031, `lookup.py` (search, fetch), `attachments.py`, `save_attached_file`, sign-in details in `mcp_server.py`, `tests/test_chatgpt.py`. The live test needs Alex's ChatGPT account: `docs/chatgpt-test.md`. AI calls now run on worker threads, so a slow file no longer holds up the site.

## 2026-12-22 (overnight): review rounds

Alex asked for repeated review and improvement, with commits as needed. The scorecard was already at 0 from all targets, so these rounds looked at what it doesn't measure.

**Rounds 1 to 3: done.** `tests/test_speed.py`, `tests/test_catch_up.py`.
- Pages ask the database a steady number of questions, however many files, notes and versions a project has. On a large made-up project the session page went from 297 to about 60. Page output was compared before and after: the same.
- The brief after a long absence listed the oldest changes, left out the newest and didn't say so. It now lists the newest and counts the rest. The same goes for older notes.
- An AI catching up no longer gets every item twice (107 KB down to 46 KB on the same large project). Drafts still come in full.
- A page left open after signing out says so instead of just no longer updating.
- Uploads no longer wait for the separate reader to start (about 1.5 to 2.5 seconds): one starts with Relay, and the next as soon as one is taken.
- A full file reader says "try again in a minute"; a very slow attachment download is given up on after two minutes; search puts whole-word matches first.

**Round 5, finding out-of-date numbers: done.** `packages/artifacts/tests/test_phrasing.py`. Tried on 56 new lines of the kind people write. Negative numbers were never flagged: a free cash flow of -45 that became -62 went unnoticed. They are now, however they're written. Also understood now: "18 percent", "15 turns", "$(45)m", and FCF for free cash flow. "Ticket prices average $62" is no longer taken for the target price without asking. Compared on the real Sphere files (two model versions, four documents): the same places flagged as before, none new.

**Round 6, inserted rows: done.** `relay_artifacts/align.py`, ADR 0032, `packages/artifacts/tests/test_moved_rows.py`. After one inserted row, Relay reported every cell below it as changed, flagged correct numbers and missed real changes. Rows, columns and renamed sheets are now matched first. Checked with files Excel itself changed, from a copy of the real Sphere model: inserted rows went from 2,537 reported changes to only the real ones. The false "may not be recalculated" warnings are gone too (864 of them after changing one input).

**Round 7, charts and page headers: done.** `extract.py` (`_charts`, `_docx_edges`), `packages/artifacts/tests/test_outside_the_text.py`. PowerPoint charts, and headers, footers, notes and text boxes in Word, are now checked for old numbers. On the real Sphere files this found a page header and two chart entries in the older versions that still had the old price target; the current versions are fine.

## 2026-12-24: numbers inside pictures (merged and live 2026-12-24)

`relay_artifacts/pictures.py`, `relay_api/pictures.py`, migration `b2e6f4a9d1c8`, ADR 0033, AI tools `open_picture` and `save_picture_numbers`, `tests/test_pictures.py`, `packages/artifacts/tests/test_picture_files.py`. Checked on real files through a temporary public address: the four charts in the real write-up are found and handed over, logos are left out.

Rehearsed 2026-12-24 with `docs/picture-test.md`: Claude Code drove the connector through a public address and read five pictures without seeing the answers. All 46 printed numbers were right and all 3 planted old ones were found. These were clean, made-up charts.

A second AI, told nothing about the feature, did it by itself on small, tilted, blurry copies: 46 of 46, and 3 of 3.

**Run-through, 2026-12-24** (three AI testers on a throwaway local copy: pages on desktop and phone, two people with an AI each, and the reader above). Fixed, all in this feature:
- The last reading of a picture won, so one misread could remove a real warning and call it "fixed". Now it takes a second look (ADR 0033).
- Reading a picture again brought back ticked places, listed a number twice, or left an empty checklist open.
- "No document still quotes the old numbers" was said while pictures hadn't been read. "Ready to send?" showed green and didn't name old numbers in pictures.
- "2,000", "$.55" and ".5%" weren't seen as numbers, in ordinary text either.

**Then the rest of the app (Alex: "fix those things and work on any other improvements"). Done**, `tests/test_page_fixes.py`, and acted out in Chrome at 1440, 1000 and 390 pixels wide:
- Each pane scrolls by itself. Between 681 and 1120 pixels the file list stays and a bar switches between session and file (before, the file opened far below).
- The session opens at the newest entry, follows new ones, and keeps your place when you come back from a file or a form.
- "Upload a new version" takes a file with any name, if it's the same kind. Adding a file that already exists says what to do instead.
- The page shows the picture a number was read from.
- A refused form keeps what you typed (not passwords); a mistyped command gets a suggestion.
- A file that's too big is caught before it's sent, and gets a normal page if it isn't.
- Smaller: a file Relay can't read says so at once; an AI that only read a picture counts as active; percentages show as 9.3%, not 0.09; new numbers carry the document's unit ($306m); copy buttons; one checklist for all pictures in a version.

Left alone: reloading the page that shows a new access token can make a second token (browsers ask first).

Not a bug: a minus sign is ignored when matching, on purpose, because decks write a cost of 45 as "($45m)".

Not checked yet: Claude on the web, a real deck, a real phone.

Alex chose to merge before the Claude test (`docs/picture-test.md`), so that test is still to do, now on the live site or a test copy. Backup from just before: `relay-20261224-202319`.

Work on this branch happens in its own folder (`git worktree`), because the live site runs from the main one and restarts by itself.

## Next (needs people)

- Alex: turn on two-step sign-in at `/account`; say which ChatGPT plan to test with; pick a mail service (or leave email off).

0. Done 2026-12-10: solo test with real Claude (see above).
1. Alex (put off to a later day on 2026-12-21): run `start-relay.ps1`, then `docs/guard-test.md` with real Claude. Tailscale and the first account are ready.
2. Live session with both pilot users on the real app: sign up, invite, connect Claude (try OAuth "Sign in", then the header token as fallback), run relay-sync on both machines, and redo the Sphere workflow on synthetic files. Record the results for ISSUES U1, U2, U4, U5, U6.
- Dev machine: PostgreSQL 17 runs as a Windows service on 127.0.0.1:5432. The superuser password is in the repo's ignored `.env`.

## Decisions made

See `docs/adr/`. Key ones: files are stored in Relay itself, not a third-party drive (0010). Milestone 1 is reordered around the two-person workflow (0011). The core is model-agnostic (0012). The test server has no login but uses a secret URL and fake data (0013). The repo is public (0014).

## Open issues

See `docs/ISSUES.md`.
