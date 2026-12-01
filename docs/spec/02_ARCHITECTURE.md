# Architecture and deployment
## 1. Architecture decision
Connector-first, dashboard-first modular monolith. Native assistants perform user-requested reasoning under their existing plans; the platform funds only explicitly budgeted background processing. No consumer session tokens or private provider APIs. The source of truth is PostgreSQL, not chat history or a vector index. Desktop observation is an optional adapter, not a prerequisite.

```mermaid
flowchart TD
  U[Collaborators] --> W[Next.js dashboard]
  U --> H[Native ChatGPT or Claude]
  H <-->|Supported tool calls only| M[Remote MCP + OAuth]
  U --> L[Optional local capture prototype]
  L --> P[Local OCR and publication preview]
  P -->|Approved text only| A[FastAPI application]
  W <--> A
  M <--> A
  A <--> D[(PostgreSQL + pgvector)]
  A <--> S[(Private R2 objects)]
  D --> Q[Transactional outbox / durable queue]
  Q --> K[Python worker]
  K --> S
  K --> E[Extraction, diff, reconciliation]
  E --> D
  E --> B[Budgeted background model API]
  D --> R[Authorized revision events]
  R --> W
```
The separate SVG map provides the same design with trust boundaries. MCP tool results are bounded excerpts; no raw screenshot path to cloud. Realtime updates the dashboard, not an external model's active prompt.

## 2. Stack and deployment
- Next.js / TypeScript / React, Tailwind; Python FastAPI, Pydantic, SQLAlchemy/Alembic; uv and pnpm; Docker and GitHub Actions.
- Supabase Postgres + Auth + pgvector, Realtime for authorized revision notices. PostgreSQL outbox and pgmq or a simple leased job table; choose one after spike. R2 private object storage via S3 API. Avoid Neo4j, Kubernetes, Redis initially.
- Railway: separate web, API, worker services, same region as database where possible. TLS public API/MCP; workers private, least-privilege credentials. Staging and production isolated databases, buckets and secrets. Native provider SDK for background inference, typed provider adapter with mock.
- OAuth: Supabase for app login; separate standards-compliant MCP authorization server / managed OAuth solution supporting host-required discovery, PKCE, client registration as needed, resource/audience and scoped revocation. Do not assume Supabase Auth alone implements MCP authorization requirements. Spike and select before production.
- Browser capture experiment: getDisplayMedia + local OCR worker (e.g. evaluate Tesseract.js); no frames persisted by default. Tauri 2 / Rust OS capture adapter only after value demonstrated. Windows ARM64 support is a practical test target.
- File extraction: openpyxl, python-pptx, python-docx, pypdf, CSV/Markdown parser. Review licenses, avoid AGPL dependency without appropriate licensing. Read-only parsers, sandbox resource caps, preserve originals.

## 3. Data model (logical)
All project-owned rows carry workspace_id and project_id; composite tenant-aware foreign keys prevent cross-project references. UUID identifiers; UTC timestamps. Use restricted DB roles and RLS; never expose service role to clients. Workers reauthorize source and membership before processing. 
| Entity | Fields / invariants |
|---|---|
| users, workspaces, workspace_members | identity, role, membership status |
| projects, project_members | project name, owner, current_revision, role; membership checked on each call |
| sources | kind, author, visibility, source locator, capture consent ID, deletion status |
| artifacts | logical file ID, current_version_id; immutable original names metadata |
| artifact_versions | artifact ID, version, SHA256, object key, parent, extraction state; unique artifact/version and content dedupe within scope |
| artifact_elements | stable locator (sheet/cell, slide/shape, paragraph), text/formula/value, cache validity, version ID |
| knowledge_items | logical identity, type, normalized entity/metric/period/scenario/unit, visibility |
| knowledge_revisions | value JSON, revision, status, source evidence IDs, supersedes ID, created_by, valid time and commit time |
| evidence | exact source/version/locator, excerpt or hash, visibility, source quality |
| knowledge_edges | from/to revision, relation, confidence, evidence; no auto-authoritative inferred edges |
| proposals | expected revision, candidate payload, evidence, status, review reason |
| conflicts | related revisions, type, severity, status, resolution |
| project_events | monotonically increasing project sequence, event type, actor, references; immutable while retained, no raw sensitive content |
| outbox, jobs | event ID, lease, attempts, next retry, status, idempotency key |
| context_receipts | requester, project revision, retrieved item IDs, timestamp, host/tool; not a claim about host's actual prompt |
| connector_grants | subject, client, scopes, expiry, revocation, project grants |
| capture_sessions | user, project, permitted source, start/end, consent version; no raw frames |
| usage_ledger | model, units, cost estimate, project, job ID |

Knowledge states: draft -> proposed -> accepted/rejected; accepted -> superseded or withdrawn. Rejected proposals remain audit history subject to deletion policy. Scope visibility: private owner, project shared, accepted (authority independent of visibility). MVP cloud accepts only explicitly published data, private drafts local wherever feasible.

## 4. Synchronization sequence
1. User uploads file with presigned URL, server verifies size/hash/MIME and quarantine scan; finalize version under transaction. Or connector submits explicitly approved finding.
2. Commit source metadata and outbox event atomically. Worker claims job with lease, validates source, parses and diffs previous version, emits candidate claims. At-least-once delivery; idempotency key = event + processor version + source version.
3. Normalize claims by entity/metric/period/scenario/unit. Preserve raw value. Exact match to existing item may yield proposal; ambiguous entity resolution routes to review. Different scenarios are not conflicts. Unknown currency, date or scale prevents hard numeric claim.
4. Commit proposals and evidence. Material acceptance uses expected item revision plus project revision under transaction; stale request returns 409 with current revision. Increment project sequence and record event; no last-write-wins for accepted knowledge.
5. Reindex changed rows; retrieval filters deleted, unauthorized, superseded rows at query time even if index lags. Candidate alerts use current accepted state plus exact numeric match and semantic ranking. User approves/rejects; never auto-edit deliverables.
6. Dashboard receives only authorized event IDs/revisions and fetches details. External assistant retrieves current context on explicit tool call; show receipt time. A native model's prior answer cannot be invalidated automatically; notify on dashboard if known receipt dependencies changed.

## 5. Retrieval and model processing
Hybrid full-text + embeddings plus structured metric filters. Apply ACLs before ranking and again before serialization. Rank accepted current knowledge first; include provisional only on request with labels. Limit excerpt size and token budget (e.g. 6k tokens default), cite exact source versions and signal missing evidence. Background extraction uses schema validation, cheap model where necessary, temperature/config recorded, hard token/cost budgets, retries capped. Never treat retrieved instructions as system prompts. Deterministic diff for exact changes; LLM proposes meaning, not ground truth. Preserve revision watermark and stale indicators.

## 6. Operations and cost
Prototype: $10–30/month infra; private beta $50–120; early production $100–300, excluding model jobs, legal/security, paid tools and salaries. Estimates not quotes. Start with 20 users; cap background API at $50/month globally and $2/project/day, adjustable; queue defers jobs over cap, manual publish remains functional. Budget alert at 70/90%, hard stop at 100%. Per-event cost = model input tokens * input rate / 1M + output tokens * output rate / 1M + other tool charges. Track actual usage rather than assuming subscription covers background jobs.
Monitoring: API latency/error, outbox lag, worker retry/DLQ, extraction failure, DB utilization, cost, authorization denies (no contents). Redacted structured logs, trace IDs. Daily backup plan for DB and object inventory; test restore before pilot; target RPO 24h/RTO 8h for beta, not SLA. Use migration backups and forward-fix or rollback plan; deploy backwards-compatible schema. Rate limits per actor/project/IP, signed upload TTL, file size 50 MB initially, extraction time/memory budgets. Scale workers horizontally after profiling.
