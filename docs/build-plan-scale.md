# Build plan: beyond two people (S1 to S7)

**Status:** approved by the owner on 2026-12-02 ("plan more in depth, then build. S6 is in"). Each chunk is committed and pushed on its own, with HANDOFF.md updated and edge-case tests.

**Ground rules for every chunk**
- Free and local only. Nothing is hosted, and no cloud account is created.
- Existing behaviour and the 105 existing tests keep passing. The pilot keeps working on today's settings with no new configuration.
- New settings have safe defaults and are listed in `docs/configuration.md`.
- Every chunk ends with: self-review of the diff, the full test suite, a HANDOFF update, then a commit and push. CI must be green before the next chunk.

---

## S1. Cloud file storage (S3-compatible)

**Goal:** the app can keep files in Cloudflare R2, AWS S3 or any S3-compatible store instead of local disk, chosen by a setting.

**Design**
- `storage.py` gets a small interface: `put(sha256, data)`, `get(key)`, `exists(key)`, `check()` (for readiness) and `iter_keys()` (for backups). `LocalStorage` and a new `S3Storage` both implement it. `local_path()` is dropped; nothing outside storage uses it.
- `RELAY_STORAGE=local` (default) or `s3`. For S3: `RELAY_S3_BUCKET`, `RELAY_S3_ENDPOINT` (blank for AWS), `RELAY_S3_REGION`, `RELAY_S3_PREFIX`, with credentials from the standard AWS environment variables.
- Keys stay as the SHA-256 of the content, under an optional prefix. `put` is skipped when the object already exists (same content, same key). Both backends check that the key matches the content's hash before writing, so a bug can't store a file under the wrong name. `get` re-checks the hash on read and raises if the stored bytes are corrupt.
- One storage object is made per app (`make_storage(settings)`).

**Library:** `boto3` (runtime). Tests use `moto` running as a real local HTTP server (dev only), so the real S3 code path talks HTTP. This is free and needs no Docker.

**Edge-case tests**
- Round trip for empty-ish (1 byte), binary and 5 MB data, on both backends (shared test suite run against each).
- Same content uploaded twice writes once.
- Key that isn't a 64-character lowercase hex string is refused (path traversal such as `../x`).
- Key that doesn't match the data is refused.
- Missing object gives a clear "not found" error, not a crash.
- Corrupt object (bytes changed behind the app's back) is detected on read.
- Prefix keeps two apps in the same bucket apart.
- Bucket missing or unreachable: `check()` fails and `/ready` reports it.
- Full app flow (upload, download, change check) runs on S3 storage end to end.

---

## S2. Cleanup job

**Goal:** expired and dead rows don't pile up (ISSUES U8).

**What gets deleted** (each with a grace period so recent history stays visible for debugging):
- OAuth pending requests past expiry.
- OAuth codes past expiry or used, after 1 day.
- OAuth refresh tokens expired or revoked, after 7 days.
- Sessions and access tokens expired or revoked, after 7 days. A token still pointed at by a live refresh token is kept (the foreign key is set null on delete anyway, but we don't break a live chain).
- Invites expired or used, after 30 days.
- Editing claims past expiry (immediately; they're just markers).
- Idempotency records older than 30 days.

**Never deleted:** users, projects, file versions, log items, events, receipts.

**How it runs**
- `relay_api.maintenance.cleanup(db, now)` returns counts per table. `now` is passed in, so tests control time.
- CLI: `uv run relay-admin cleanup` (dry run with `--dry-run`).
- Optional in-app timer: `RELAY_CLEANUP_MINUTES` (default 60, 0 turns it off). It runs in a background thread and logs counts. Failures are logged, not fatal.

**Edge-case tests**
- Rows exactly at the cutoff are kept; one second past are deleted.
- Live tokens, live invites and live claims are untouched.
- An access token linked to a live refresh token is kept.
- Running twice in a row deletes nothing the second time.
- Dry run reports the same counts and deletes nothing.
- After cleanup, a user with a live session and a live OAuth connection still works end to end.
- The timer setting 0 starts no thread.

---

## S3. Rate limits and quotas

**Goal:** one person, script or misbehaving AI can't flood the app or fill the disk.

**Design**
- An in-memory limiter (token bucket) keyed by caller. One process only; that is stated in the docs as a limit, and the interface allows a shared store later.
- Caller identity: the signed-in user when there is one, otherwise the client IP. The `X-Forwarded-For` header is trusted only when `RELAY_TRUST_PROXY=true` (needed behind a tunnel), and then only its first entry.
- Buckets (defaults, all configurable):
  - Login and sign-up: 10 a minute per IP, and 5 failed logins per email per 15 minutes. After that, logins for that email are refused with the same wording for 15 minutes, whether or not the account exists, so the limit doesn't reveal which emails are registered.
  - OAuth endpoints (register, authorize, token): 30 a minute per IP.
  - Uploads: 60 an hour per user.
  - Everything else under `/v1` and `/mcp`: 300 a minute per user.
- A refused request gets `429` with `Retry-After` and the usual error envelope.
- Quotas, checked inside the upload transaction:
  - Per-project storage: `RELAY_PROJECT_QUOTA_MB` (default 2048). Counts the size of every version. Re-uploading identical content to the same file is free (it isn't stored again).
  - Projects per user: `RELAY_MAX_PROJECTS_PER_USER` (default 50).
- `RELAY_RATE_LIMITS=false` turns limiting off (quotas stay on).

**Edge-case tests** (with an injected clock, no sleeping)
- The Nth request passes and the N+1th gets 429 with a sensible `Retry-After`; after the window it passes again.
- Two users don't share a bucket; two IPs don't share a bucket.
- Forged `X-Forwarded-For` is ignored unless trusting a proxy is turned on.
- Failed-login lockout gives the identical message for real and unknown emails, and a successful login doesn't reset someone else's lock.
- A correct password during lockout is still refused (otherwise the lockout is useless).
- Upload exactly at the quota passes; one byte over fails with a clear message, and nothing is stored.
- Project cap: the 50th project passes, the 51st fails.
- Health and readiness endpoints are never limited.

---

## S4. Backups and restore

**Goal:** a backup that has been proven to restore.

**Design**
- `relay-admin backup --out <dir>` writes one folder:
  - `db/<table>.jsonl`, one file per table, rows in foreign-key order, read in a single repeatable-read transaction so the snapshot is consistent.
  - `files/<key>`, every stored object referenced by a file version, copied from whichever backend is in use.
  - `manifest.json` last, with the schema version (Alembic head), row counts, and the SHA-256 of every table file and object. A backup with no manifest is incomplete and restore refuses it.
- `relay-admin restore --from <dir>` restores into an **empty** database (refuses otherwise unless `--i-know-this-wipes` is passed, which tests use) and into the configured storage. It checks every hash before writing anything, runs Alembic to the backup's schema version, inserts in foreign-key order, resets the auto-number sequences, then verifies row counts.
- `relay-admin verify-backup --from <dir>` does all the checks without restoring.
- Why not `pg_dump`: the Postgres client version must match the server, which breaks on CI and on mixed machines; files also live outside the database. This format is version-independent and covers both. For a large deployment, use the host's own Postgres backups plus bucket versioning; that's noted in the docs.

**Edge-case tests**
- Full round trip: build a project with users, invites, versions, log items with history, events, OAuth rows and receipts; back up; restore into a wiped database and fresh storage; every row and every file matches; the app works on the restored data (login, download, new upload continues the version numbers, new log items continue numbering, sequences continue).
- Non-ASCII names, JSONB fields and timestamps survive exactly.
- Restore into a non-empty database is refused.
- Missing manifest, missing file, a changed byte in a table file or an object, and a schema version newer than the code are each refused with a clear message, before anything is written.
- Backing up while an upload happens produces a consistent snapshot (no version row without its file).
- Local-to-S3 restore works (moving storage backends is a migration path).

---

## S5. Monitoring basics

**Goal:** when something goes wrong in a hosted app, there is a record of it and a way to see health.

**Design**
- One JSON log line per request: time, request id, method, path (no query string), status, duration, user id if known. Never the `Authorization` header, cookies, query strings, tokens or file contents.
- Any unexpected error returns the standard envelope (`500`, `internal`, request id) with no stack trace, and the full trace goes to the log with the request id.
- `/ready` checks the database and storage and returns `503` naming which failed.
- `/v1/admin/stats`, readable only with `RELAY_ADMIN_TOKEN` (off when unset): uptime, request counts by status class, 429 count, error count, last cleanup result, storage backend name. No user data.
- `RELAY_LOG_FORMAT=json|text` (text default for local use).

**Edge-case tests**
- A route that raises gives 500 with the envelope, no trace in the body, and a log line with the same request id and the trace.
- A request with a bearer token, a cookie and `?token=` in the query leaves no secret in the logs.
- Storage down: `/ready` is 503 and names storage; database down: names the database.
- Admin stats: no token configured gives 404; wrong token gives 404 (doesn't reveal the endpoint); right token works.

---

## S6. Workspaces (teams)

**Goal:** a team owns several projects and manages people in one place.

**Model**
- `workspaces` (id, name, created_at) and `workspace_members` (workspace_id, user_id, role: `owner`, `admin`, `member`).
- Every project belongs to exactly one workspace (`projects.workspace_id`, not null). Each user gets a personal workspace on sign-up. The migration creates one per existing user and moves each existing project into its owner's personal workspace, so nothing changes for the pilot.
- Workspace invites: single-use, expiring links like project invites, for `admin` or `member`.

**Access rules** (all enforced in the one `_membership` check)
- Workspace `owner` and `admin` act as project owner on every project in the workspace, even without a project membership row.
- Workspace `member` gets no project access by itself. They see the workspace's project list (names only) and need a project invite or an admin to add them.
- Only workspace members can be added to a workspace's projects directly by an admin. Project invite links still work for outsiders (guests), keeping today's behaviour.
- Removing someone from a workspace removes them from all its projects and revokes their access tokens and OAuth grants for those projects, in the same transaction.
- New: project owners and workspace admins can remove a project member or change their role. The last project owner can't be removed or demoted.
- A workspace must always keep at least one owner. Only owners can make or remove owners or admins.
- An access token stays scoped to its single project, whatever the workspace role.
- Outsiders get the same 404 for a workspace that exists and one that doesn't.

**Surfaces**
- API: create, list and rename workspaces; list, change and remove members; workspace invites; create a project in a workspace; list a workspace's projects; remove or change a project member.
- Web pages: workspace list on the home page, a workspace page (projects, members, invite link, role changes), project creation picks a workspace, a members section on the project page.
- MCP: `list_projects` adds the workspace name. No new tools.

**Edge-case tests**
- Migration on a copy of a populated database: every project ends up in its owner's personal workspace; roles and access unchanged.
- Admin without a project row can read, upload and review; an access token they create works; a plain member can't see project contents.
- Removing a member immediately kills their sessions' access to that workspace's projects, their access tokens and their OAuth refresh tokens for those projects, but not their access to projects in other workspaces.
- Last owner can't leave, be removed or be demoted; two owners can each step down once.
- An admin can't remove or demote an owner, or promote anyone to owner.
- Workspace invite reuse, expiry and accept by an existing member (no downgrade).
- Outsider and fake ids produce identical 404s for workspaces, members and invites.
- Creating a project in a workspace you're only a `member` of is allowed; in one you're not in is a 404.
- Project count quota from S3 counts per creator across workspaces.
- Backup and restore (S4) include the new tables (the round-trip test is extended).
- The existing 105 tests pass unchanged, except where they assert the shape of a project listing.

**Deferred:** moving a project between workspaces, Postgres row-level security, SSO, billing.

---

## S7. Security review pass

**Goal:** a fresh, adversarial read of everything built in S1 to S6, then fixes.

**Steps**
- Review the full diff since `adb7ad5` against a checklist: access checks on every new route and tool, 404-not-403 for outsiders, CSRF on every new form, HTML escaping on every new page, secrets in logs, SSRF via storage endpoint settings, path traversal in backup and restore paths, race conditions (removal versus upload, quota versus concurrent upload, last-owner checks under concurrency), rate limits around every login-like door.
- Add a regression test for each real finding, fix it, and log anything deferred in ISSUES with a reason.
- Update ADR 0018 (workspaces now exist) and write ADRs for storage, backups and rate limiting.

---

## What I need from the owner

Nothing to start. Later: hosting choice (D2), license (D1), and whether the default limits and quotas above suit you.
