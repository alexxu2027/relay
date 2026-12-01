# Engineering handoff
## Repository and conventions
Proposed monorepo: apps/web (Next), apps/api (FastAPI), apps/worker, packages/project_state (Python), packages/artifacts, packages/contracts (JSON Schema + generated TS), integrations/mcp, experiments/capture, database/migrations, evals/fixtures, tests, infra, docs. Keep framework-independent domain logic and fixtures separate. pnpm, uv, Docker Compose for local DB/S3-compatible development or managed dev project; ARM64-compatible images. Pin dependency versions, lockfiles, CI and license review. No secrets or real project files in git.

## Initial API contract
Version /v1, JSON, bearer auth; RFC-style error envelope {code,message,request_id,details}; cursor pagination. 401 missing/invalid token; 403/404 unauthorized without revealing existence; 409 stale revision; 413 oversized; 422 invalid schema; 429 quota; 503 temporarily unavailable. Mutations accept Idempotency-Key scoped to actor/project/action, bind to payload hash. Use server-generated timestamps and IDs.
| Method/path | Contract |
|---|---|
| POST /projects | {name}; returns project, revision |
| POST /projects/{id}/invites | {role,email?}; expiring single-use invitation |
| POST /invites/{token}/accept | authenticated acceptance, role enforced |
| GET /projects/{id}/state | authorized current state + revision |
| POST /projects/{id}/uploads | filename, bytes, sha256, artifact_id?, expected_parent; returns presigned URL |
| POST /uploads/{id}/finalize | verifies uploaded content; returns version and job |
| POST /projects/{id}/findings | claim, source, visibility; returns draft |
| POST /projects/{id}/proposals | item, expected_revision, proposed value, evidence |
| POST /proposals/{id}/review | accept/reject, expected_revision, reason; transaction |
| GET /projects/{id}/context | topic, include_drafts, limit; revision and citations |
| GET /projects/{id}/events | after_seq, cursor; authorized events |
| GET /projects/{id}/conflicts | status, cursor |
| POST /projects/{id}/export | job to export permitted files and state |
| DELETE /projects/{id} | owner confirmation, deletion job |
| POST /connector-grants/{id}/revoke | immediately deny future calls |
| GET /health, /ready | service health; no secrets |
| POST /mcp | authenticated MCP transport, tool definitions in integration doc |

## Event envelope example
```json
{
  "event_id": "uuid",
  "schema_version": 1,
  "workspace_id": "uuid",
  "project_id": "uuid",
  "sequence": 42,
  "type": "artifact.version.published",
  "actor_id": "uuid",
  "occurred_at": "2026-11-30T20:00:00Z",
  "resource_id": "uuid",
  "visibility": "project",
  "correlation_id": "uuid"
}
```
Event types: artifact.version.published, extraction.completed/failed, finding.published, proposal.created/accepted/rejected, conflict.detected/resolved, source.withdrawn, grant.revoked. Do not include contents in realtime events or logs. Use per-project sequence to catch missed events; clients refetch state on gaps.

## Implementation sequence
1. G0 provider spike, consent and threat model. Mock provider for CI. Decide OAuth server implementation after compatibility test.
2. Scaffold, migrations, auth and membership; adversarial tenant tests first. Deploy dev/staging, CI lint/typecheck/pytest and frontend tests.
3. Immutable artifact upload/finalize + worker + local fixtures; verify idempotency, extraction limits, errors and object cleanup.
4. Findings, revisions, review UI, current-state brief with citations. Deliver two-user vertical slice before LLM extraction.
5. MCP read/draft tools sharing same domain services and ACL. Test host plans, fallback, revocation and quotas.
6. Deterministic numeric diff and candidate extraction, stale conflict alerts, audit/export/deletion. Evaluate with labeled fixtures.
7. Controlled browser capture experiment; pilot and decide desktop investment.

## Definition of done
Each issue has acceptance criteria, migration/rollback notes, permission tests, observability, error states, docs and passing CI. No feature labeled complete solely on mock tests when provider compatibility required. Never use a service-role key client-side. No background API calls beyond budget; no hidden capture. Do not silently alter original files. Require explicit approval for dependencies, provider credentials, production deploys and real data.

## First implementation prompt (copy into coding agent)
You are implementing Relay v0.1. Read all planning docs, especially PRD, integration constraints and ADRs. First produce a short repo inventory and implementation plan; do not assume a repo exists. Execute G0 and milestone M1 only. If real provider access is unavailable, create a documented manual test checklist and mock MCP client; mark live integration unverified. Scaffold a modular monorepo using Next.js/TypeScript, FastAPI/Python, PostgreSQL, pnpm and uv. Implement tenant-aware membership, migrations, invitations, basic project dashboard and manual context publishing/retrieval with source and revision. Add two-user isolation and authorization tests, CI, .env.example, reproducible local setup and seed synthetic fixtures. Do not create proprietary chat, capture AI interfaces, use consumer tokens, add unapproved services, upload real data, or deploy production. Keep all secrets out of git. Record architectural deviations in ADRs. At completion report files changed, exact commands/test results, remaining blockers and next milestone. Prefer a working vertical slice over scaffolding unused features.
