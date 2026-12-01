# Security, privacy and governance
## Threat model
Assets: project files, extracted claims, user identities, grants, screenshots (volatile), cost budgets. Actors: external attacker, malicious collaborator, compromised connector, injected document, accidental oversharing, operator mistake. Trust boundaries: local device, browser/native host, public API/MCP, cloud DB/storage, background model vendor. User consent does not supersede third-party licenses or workplace policy.
| Threat | Required mitigation / test |
|---|---|
| Cross-tenant IDOR or vector leakage | RLS, composite keys, scoped retrieval before ranking, final serialization check, malicious ID fixtures |
| Private source becomes shared via derivation | inherit intersection of evidence ACLs; separate explicit publication; no implicit permission upgrade |
| Token theft/replay | PKCE, short-lived scoped audience-bound tokens, revocation, no secrets in logs, rate limits |
| Malicious document or prompt injection | treat content as data, allowlisted tools, no arbitrary URL fetching or shell execution, human review writes |
| Upload malware/zip bomb | quarantine, MIME sniffing, archive expansion limits, sandboxed parser, no macro execution |
| Accidental capture | selected source only, visible indicator, local preview, fail closed, no audio, pause/stop |
| Stale or conflicting accepted fact | optimistic concurrency, source/version evidence, review before commit |
| Cost abuse | per-user/project rate limit, queue caps, provider budget, kill switch |
| Insider/operator exposure | least privilege, audited access, no content analytics, secret rotation |
| Third-party market data or MNPI | prohibit unapproved materials, explicit data rights, no regulated pilot without compliance review |

## Data lifecycle (proposed policy, legal review needed)
Raw screenshots: RAM only, discarded after OCR, never transmitted by default. Unpublished local drafts: expire at session end; no telemetry contents. Published files and knowledge: retained while active project, exportable. Operational logs: 30 days, metadata only. Deletion: immediately revoke access and stop processing; remove live objects, derived indexes and jobs within 7 days target; backups expire within 30 days target subject to actual provider configuration. Document exceptions, legal holds and provider retention; no promise of absolute deletion from external AI host transcripts. Project event log immutable during ordinary operation but subject to privacy deletion; retain only nonidentifying tombstones as needed. Removal of source withdraws or revalidates dependent knowledge. Membership revocation denies future reads; cannot claw back data already copied into another host or downloaded.

## Release checklist
Privacy notice, terms, source consent, connector scope disclosure, data map and subprocessors, deletion/export tests, backup restore, incident contact/runbook, vulnerability scanning, dependency licenses, signed desktop builds if applicable. Never claim SOC2, ZDR, investment compliance or provider endorsement without verification. Incident workflow: disable affected integration, revoke grants, preserve minimal evidence, assess scope, notify as legally required, remediate, document postmortem. No training on customer content without separate explicit rights and consent. Use synthetic fixtures or separately licensed/authorized benchmark content.
