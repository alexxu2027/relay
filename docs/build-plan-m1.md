# Build plan: milestone 1, work that needs no human testing

Approved by the owner 2026-11-30 ("simple login is fine, plan and build those things"). Each chunk ends with self-review, tests passing, HANDOFF.md updated, commit and push.

## Chunks

| # | Chunk | Done when |
|---|---|---|
| C0 | This plan, documentation re-check of provider connector support | ISSUES.md updated with what the official pages say today |
| C1 | **Change tracker** (`packages/artifacts`) | Tests on generated synthetic .xlsx/.pptx/.docx pass: changed cells found; stale cached formulas flagged; deck and write-up locations using old numbers flagged; unchanged values (e.g. downside) and other periods not flagged; unit variants ($365m vs 365,000,000) matched. CLI works. |
| C2 | **App core** (`apps/api`): PostgreSQL schema and migrations, simple login, projects, members, single-use expiring invites, file versions (never overwritten), project log with revisions and conflict detection, event feed, context brief, minimal web pages | Isolation tests first: outsider and malicious IDs get 404, viewer cannot write, two approvals of the same revision give one success and one 409, idempotent retries |
| C3 | **Upload-time change checks** | Uploading model v2 records the cell changes and opens items for stale deck/write-up references, end to end through the API |
| C4 | **Real connector** (MCP on the app) | Same tools as the test server plus file-editing status, running on real app data with per-user access tokens. Tests with a standard MCP client, including revoked and foreign-project tokens |
| C5 | **Folder helper** (`apps/sync`) | Two simulated users with two folders: saves upload, newer versions download, simultaneous edits never overwrite (conflict copy kept), editing claims shown |
| C6 | **Connector OAuth login** | Discovery, dynamic client registration, PKCE, token audience and revocation tested with the MCP SDK client. Live Claude check stays a human test. |
| C7 | **Hosting recommendation** | Written comparison of free options and a recommendation. Nothing is set up without approval. |

## Technical choices (deviations recorded as ADRs)

- **Login (ADR 0015):** email and password, hashed with the standard library's scrypt. Sessions and personal access tokens are random, stored only as hashes, and can be revoked. No email sending: invites are copyable links.
- **Connector auth (ADR 0016):** Claude's connector settings accept a fixed key in a request header with "No sign in" (support page re-checked 2026-11-30). Milestone 1 uses a per-user, revocable, project-scoped access token that way. OAuth (C6) follows for hosts that need it.
- **Web pages (ADR 0017):** for milestone 1, a few plain server-rendered pages from the API (sign up, log in, project page, approve or reject drafts, invite link). This replaces the spec's Next.js dashboard for now, because it means one language and fewer moving parts. The Next.js dashboard comes later.
- **Tenancy (ADR 0018):** the project is the isolation boundary. Every project-owned row carries `project_id`, with composite foreign keys. The spec's "workspace" level and Postgres row-level security are deferred; access is enforced in one place in the code and covered by adversarial tests.
- **Processing (ADR 0019):** change checks run inside the upload request for files up to 20 MB, with no job queue yet. The spec's outbox and worker come when files or load require them.
- **File storage:** local disk behind a small interface, so S3 or R2 can replace it at hosting time. Content is addressed by SHA-256.
- **Dependencies (all free, permissive licenses):** FastAPI, SQLAlchemy, Alembic, psycopg, Jinja2, python-multipart, openpyxl, python-pptx, python-docx, mcp, uvicorn, httpx, pytest. No paid services.

## Not in this plan

Live tests with real AI accounts, hosting setup, the Next.js dashboard, screen capture, AI-based extraction.
