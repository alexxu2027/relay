# 0011. Milestone 1 rebuilt around the two-person workflow

**Status:** Accepted, 2026-11-30, by the owner

**Context.** In the spec, M1 is logins, invites, a dashboard and hand-published findings. The spreadsheet comparison arrives in M3, around week 6. The founding problem, though, was a model revised by one collaborator's AI with no record of what changed. The other collaborator had to compare it cell by cell. The spreadsheet comparison fixes that, needs no provider approval, and is plain code.

Also, in the spec's M1 nothing can become "accepted" (the review flow is M3), so the context brief, which leaves drafts out by default, would always be empty.

**Decision.** Milestone 1 is defined by an outcome: two people repeat their workflow without forwarding AI output or sending files to each other. It contains, in order: connection test, app core, change tracker, folder helper, connector. See `docs/milestone-1-plan.md`. Login and per-project access control stay in milestone 1. The polished dashboard, invites by email and screen capture move later.

**Consequences.** The spec's G0 and parts of M1, M2 and M3 are pulled together. The spec's acceptance tests E01 to E05 still apply where their features exist.
