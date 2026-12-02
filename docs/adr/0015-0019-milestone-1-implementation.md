# 0015 to 0019. Milestone 1 implementation choices

**Status:** Accepted, 2026-11-30. 0015 was chosen by the owner; the rest were proposed in `docs/build-plan-m1.md`, which the owner approved.

## 0015. Simple built-in login

Email and password, hashed with scrypt from the Python standard library. Sessions and personal access tokens are 32-byte random values, stored only as SHA-256 hashes, and they expire and can be revoked. No email is sent: invites are single-use, expiring links that the inviter copies.
**Revisit** before any public pilot beyond the founding pair. Then add a managed identity provider, password reset and rate limiting at the edge.

## 0016. Connector auth by access token first, OAuth second

The Claude support page (re-checked 2026-11-30) allows "No sign in" connectors that send fixed request headers. So the milestone 1 connector accepts a per-user access token, scoped to one project and revocable, sent in the `Authorization: Bearer` header. OAuth for MCP is built next (chunk C6) for hosts that require it.
**Risk:** a token pasted into an AI app's settings is a long-lived secret. Mitigations: project scope, revocation, a last-used timestamp shown on the project page, and short expiry by default (30 days).

## 0017. Server-rendered pages instead of Next.js for milestone 1

The spec calls for a Next.js dashboard. Milestone 1 needs only a few pages: sign up, log in, project, review drafts, invite link. These are served as plain HTML by the API using Jinja2. That means one language, one process, and nothing to keep in sync.
**Revisit** when the dashboard needs live updates or richer interaction.

## 0018. The project is the isolation boundary

The spec has workspaces above projects and asks for Postgres row-level security. For milestone 1:
- Every project-owned table carries `project_id`, with composite foreign keys, so rows cannot reference another project's rows.
- All access goes through one membership check, and adversarial tests cover it.
- Workspaces and RLS are deferred.

**Revisit** before more than one organization uses the hosted service.

**Update 2026-12-02:** workspaces now exist; see ADR 0023. Row-level security is still deferred.

## 0019. Change checks run inside the upload request

No outbox or worker yet. Uploads up to 20 MB are parsed and compared synchronously, with time limits. Failures are recorded on the version and never block storing the original.
**Revisit** when uploads or parse time grow, or when AI-based extraction is added.
