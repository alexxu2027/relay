# Configuration

All settings are environment variables. During local development they can also go in the repo's ignored `.env` file. Every setting has a default that suits the two-person pilot.

## Core

| Setting | Default | Meaning |
|---|---|---|
| `RELAY_DATABASE_URL` | local Postgres | Database connection. |
| `RELAY_BASE_URL` | `http://127.0.0.1:8000` | Public address of the app (used in links and OAuth). |
| `RELAY_SIGNUP` | `open` | `invite`: new accounts need a live invite link (the first account is exempt). Use it whenever Relay is on a public address. |
| `RELAY_COOKIE_SECURE` | `false` | Set `true` when served over HTTPS. |
| `RELAY_MAX_UPLOAD_MB` | `20` | Largest single file upload. |
| `RELAY_SESSION_DAYS` | `14` | How long a login lasts. |
| `RELAY_ACCESS_TOKEN_DAYS` | `30` | Default access token lifetime. |
| `RELAY_INVITE_HOURS` | `72` | How long an invite link works. |

## File storage (S1)

| Setting | Default | Meaning |
|---|---|---|
| `RELAY_STORAGE` | `local` | `local` (a folder) or `s3` (Cloudflare R2, AWS S3 or any S3-compatible store). |
| `RELAY_STORAGE_DIR` | `var/storage` in the repo | Folder for `local` storage. |
| `RELAY_S3_BUCKET` | none | Bucket name. Required for `s3`. |
| `RELAY_S3_ENDPOINT` | AWS | Endpoint URL. For R2: `https://<account id>.r2.cloudflarestorage.com`. |
| `RELAY_S3_REGION` | none | Region. R2 uses `auto`. |
| `RELAY_S3_PREFIX` | none | Optional folder inside the bucket, so several apps can share one bucket. |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | none | S3 credentials (for R2, an R2 API token's key pair). |

Files are stored under their SHA-256 hash and checked against it on every read. A missing file returns `500 file_unavailable`; damaged data or an unreachable store returns `503 storage_unavailable`. `/ready` checks storage too.

## Cleanup (S2)

| Setting | Default | Meaning |
|---|---|---|
| `RELAY_CLEANUP_MINUTES` | `60` | How often the app deletes expired logins, codes, invites and markers. `0` turns the timer off. |

Run it by hand with `uv run relay-admin cleanup` (add `--dry-run` to only count). It deletes: OAuth requests past expiry; OAuth codes 1 day after expiry or use; refresh tokens, sessions and access tokens 7 days after expiry or revocation (an access token still linked to a live refresh token is kept); invites 30 days after expiry or use; expired editing claims; repeat-request records older than 30 days. It never deletes users, projects, file versions, log items, events or receipts. The app's own timer also empties the trash: projects and files deleted more than 30 days ago (ADR 0026).

## Email

| Setting | Default | Meaning |
|---|---|---|
| `RELAY_MAIL` | `off` | `smtp` sends password resets and asks new accounts to confirm their email. `file` writes messages to a folder instead, for development. |
| `RELAY_MAIL_FROM` | none | Sender, such as `Relay <relay@example.com>`. Required for `smtp`. |
| `RELAY_SMTP_HOST`, `RELAY_SMTP_PORT` | none, `587` | The mail service. The connection is always encrypted (port 465 from the start, others with STARTTLS). |
| `RELAY_SMTP_USER`, `RELAY_SMTP_PASSWORD` | none | Sign-in for the mail service. |
| `RELAY_MAIL_DIR` | `var/mail` | Folder for `file`. |

While email is off, run these on the server:

- `uv run relay-admin reset-link --email <email> --address <public address>` prints a one-time link for a new password.
- `uv run relay-admin two-step-off --email <email>` is for someone who lost both their phone and their recovery codes. Make sure it is really them.

## Reading files

`RELAY_READER` is `process` (default): uploaded files are read in a separate, restricted process. `inline` reads them inside the app, without that protection.

## Files handed over by an AI app

`RELAY_FILE_HOSTS` (default `oaiusercontent.com,openai.com`): the only sites, with their subdomains, from which Relay downloads a file that ChatGPT passes to `save_attached_file`.

## Rate limits and quotas (S3)

| Setting | Default | Meaning |
|---|---|---|
| `RELAY_RATE_LIMITS` | `true` | `false` turns request limits and the failed-login lock off. Quotas stay on. |
| `RELAY_TRUST_PROXY` | `false` | Set `true` behind a tunnel or load balancer, so the client's address is read from the last `X-Forwarded-For` entry (the one the proxy added). Assumes exactly one proxy. Leave `false` otherwise, or anyone could fake their address. |
| `RELAY_PROJECT_QUOTA_MB` | `2048` | Storage per project, counting every saved version. Re-uploading an identical file is free. |
| `RELAY_MAX_PROJECTS_PER_USER` | `50` | Projects one person can own. Projects you've joined don't count. |

Built-in request limits (in `relay_api/ratelimit.py`):

| Door | Limit | Counted per |
|---|---|---|
| Log in, sign up, reset a password, change account settings | 10 a minute | address |
| OAuth (register, authorize, token, consent) | 30 a minute | address |
| Uploads | 60 an hour | login or token |
| Everything else | 300 a minute | login or token |
| All requests | 1,200 a minute | address |
| Failed logins | 5 in a row locks that email for 15 minutes | email |

`/health` and `/ready` are never limited. A refused request gets `429 rate_limited` with a `Retry-After` header. Limits live in the app's memory, so they reset on restart and are per process.

## Backups (S4)

No settings. Commands, run on the server with the app's environment:

- `uv run relay-admin backup --out <new folder>` writes the database rows and every stored file, with `manifest.json` written last.
- `uv run relay-admin backup-daily --dir <folder> --keep 14` makes a dated backup, checks it, then removes the oldest. `scripts/schedule-backup.ps1` runs it every day on Windows.
- `uv run relay-admin verify-backup --from <folder>` checks a backup without restoring it. Exit code 1 means it isn't usable.
- `uv run relay-admin restore --from <folder>` restores into an empty database and the configured storage. Add `--i-know-this-wipes` to replace an existing database's rows.

A backup can be restored into a different storage backend (for example, local disk to R2), which is also the way to move storage. Keep backups somewhere other than the server. At larger scale, add the host's own Postgres backups and bucket versioning on top.

## Monitoring (S5)

| Setting | Default | Meaning |
|---|---|---|
| `RELAY_LOG_FORMAT` | `text` | `json` writes one JSON object per line, for a log service. |
| `RELAY_ADMIN_TOKEN` | none | Turns on `/v1/admin/stats` (send it as `Authorization: Bearer`). Without it, the page answers 404. Use a long random value. |
| `RELAY_LINK_SECRET` | random at startup | Signs the 15-minute file links the connector hands out (`open_file`, `save_file`). Without it, links stop working when the app restarts, and several app processes would not accept each other's links. Use a long random value. |

Every request writes one log line: request id, method, path (without the query string), status, time taken and user id. Headers, cookies, query strings and request bodies are never logged, and database errors hide their values. An unexpected crash returns `500 internal` with a request id and no internal details. The full trace goes to the log under the same id.

- `/health` says the process is up.
- `/ready` checks the database and storage, and returns `503` with `failed: ["database"]` and/or `["storage"]` when something is down.
- `/v1/admin/stats` shows uptime, request counts by status class, rate-limited and server-error counts, the storage backend and the last cleanup result. It contains no user data.
