# Product requirements document
Version 0.1 | Proposed | Working name: Relay

## 1. Problem and opportunity
When two people independently use AI to complete a shared project, their assistants lack awareness of teammates' research, decisions and file changes. Copying chat outputs, re-uploading artifacts and explaining revisions consumes time and introduces contradictions. The product should make project context portable and current without requiring users to abandon their existing AI products. Messaging is secondary; the central experience is coworking with shared state.

## 2. Users and jobs to be done
Primary pilot: pairs or teams of 2–5 doing research, models and presentations; students and small analytical teams. Secondary: consulting, independent research and startup teams. Avoid regulated institutional deployments until security and data rights are mature.
- Researcher: ask my existing assistant a question and access relevant teammate findings.
- Modeler: publish revised assumptions and files without manually notifying every collaborator.
- Reviewer: identify outdated numbers and unsupported claims, trace their origins and approve corrections.
- Project owner: invite people, control what is shared, export or delete the project.

## 3. Product principles
Native AI plans first; provider-neutral state; explicit project boundaries; private by default; evidence before assertion; no automatic authoritative changes from model output; minimal administrative overhead; no raw screen broadcasts. Distinguish observation, proposal and decision. Exact numbers should be verified deterministically where possible.

## 4. Core experience
1. Create project, invite collaborator via expiring link, choose role.
2. Connect supported AI host using official connector and our OAuth authorization; where unavailable, use copyable project brief and explicit publish form. No host credentials collected.
3. Upload source files or publish selected research/notes. Files acquire immutable version IDs; extraction produces draft changes.
4. Start independent native ChatGPT/Claude sessions. Use project retrieval tool or paste a generated brief. Publish findings via supported tools or dashboard.
5. See activity feed, latest files, accepted assumptions, provisional findings and conflicts. Approve or reject material proposals.
6. On a new AI query, retrieve current project state and relevant evidence. In a native host, freshness depends on tool invocation; display last successful retrieval and never imply continuous synchronization.
7. Optional later: activate a scoped capture session for approved non-AI sources, preview local extraction and publish selected events. Stop anytime.

## 5. Requirements
| ID | Priority | Requirement / acceptance |
|---|---|---|
| FR-01 | P0 | Auth, invitations, roles; unauthorized user cannot enumerate or access project objects. |
| FR-02 | P0 | Project dashboard with files, findings, decisions, activity and pending conflicts. |
| FR-03 | P0 | Upload XLSX/PPTX/DOCX/PDF/MD/TXT; preserve original binary; hash and version; report extraction limitations. |
| FR-04 | P0 | Explicit publication of notes or selected authorized AI excerpts; source and author retained. |
| FR-05 | P0 | Copyable context brief with revision, citations, open conflicts and current file links; works without connectors. |
| FR-06 | P0 | Remote MCP read tools and draft publication where host supports it; verify with real eligible test accounts before claiming support. |
| FR-07 | P0 | Candidate extraction with type, entity, period, scenario, unit, evidence, confidence; review before acceptance. |
| FR-08 | P0 | Revisioned accepted knowledge; proposal requires expected revision; concurrent edits produce explicit conflict. |
| FR-09 | P0 | Basic deterministic XLSX numeric diff and PPTX/DOCX reference checks; stale cached formulas flagged, not evaluated as fact. |
| FR-10 | P0 | Permissioned retrieval with source citations and revision watermark; private data excluded. |
| FR-11 | P0 | Export, deletion, revoke access, cost quotas, redacted telemetry. |
| FR-12 | P1 | Local-only selected-window capture experiment with preview, no audio, no automatic capture of AI interfaces. |
| FR-13 | P1 | Cloud-drive change notifications, file selection, conflict-aware versioning. |
| FR-14 | P2 | Native desktop companion, deeper Office adapters, optional automatic publication of narrowly approved data classes. |
| FR-15 | P2 | Embedded subscription inference only after explicit partner eligibility and approval. |

## 6. Non-goals
No Slack clone, native Office editor, unrestricted desktop recording, autonomous agents speaking for users, hidden AI scraping, enterprise compliance claims, or guaranteed per-turn context injection in external assistants. No requirement to use our own chat UI. No proprietary foundation model. No full semantic merge of arbitrary documents in first release.

## 7. UX surfaces
Dashboard: project switcher, members, connection state, current files and versions, findings/decisions, changes since last visit, conflicts and review queue. Context brief: choose topic, include provisional toggle, show revision and copy button. Connector setup: supported host instructions, scopes, test connection, revoke; unavailable status and fallback. Capture prototype: explicit source selection, project, persistent indicator, pause/stop, review and discard. Review: old/new values, evidence, affected artifacts, accept/reject, reason. Mobile web for reading only initially; desktop web primary.

## 8. Success measures and gates
North star: completed collaborative projects in which at least two participants retrieve or publish shared context and report fewer handoffs. Activation: two members, first shared file, first cross-user retrieval within a day. Targets (hypotheses): 50% lower manual coordination time; 80% fewer manual context handoffs; 90%+ precision on deterministic numeric alerts; 85%+ semantic precision in curated benchmark; zero cross-tenant leakage in tests. Track repeat-project rate, weekly active teams, connector success rate, fallback rate, false positives, cost per active project. Do not use raw private content for analytics.

## 9. Release acceptance
G0: prove personal-plan compatibility matrix and safe fallback; identify exact host approval path. G1: two users share a file and accepted finding, retrieve with citations; authorization and replay tests pass. G2: changed spreadsheet and corresponding outdated deck claim detected in synthetic Sphere test. G3: opt-in capture prototype passes privacy tests; not required for core beta. G4: 5–10 pilots, deletion/export/restore verified, cost caps and incident response in place. Public launch only after provider distribution, security and consent gates.
