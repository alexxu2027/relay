# Milestone 1 plan

Agreed 2026-11-30. This reorders the spec (`docs/spec/07_ROADMAP_BACKLOG.md`); see ADR 0011.

## Goal

Two collaborators redo a real two-person workflow (a stock pitch with a model, deck and write-up) on a synthetic copy. They must not forward what their AIs said and must not send files to each other.

**Test that proves it:** collaborator B's AI changes two assumptions in the model, and B saves the file into the project folder. Collaborator A then opens their own AI. It already knows what changed, who changed it, why, and which deck slides and write-up passages still use the old numbers. Neither person sent anything.

## The two pilot users

- User A works in Claude Code on their own computer. Claude can read and write local files.
- User B works in the Claude chat app (claude.ai). They upload a file, the chat edits it, and they download the result. The chat runs in the cloud, so it can reach Relay only through a remote connector. That means Relay must be reachable online.

Both are on personal Claude plans. Relay must still be model-agnostic, so each step is also tried with a second AI on a free plan.

## Steps

1. **Connection test.** A small MCP server with fake project data, read tools and one write tool. It is exposed through a temporary tunnel only during test sessions. Both users run the checklist on their real accounts. Exit: a filled-in compatibility table, or a written list of blockers.
2. **App core.** PostgreSQL holds projects, members, file versions (never overwritten), and a project log of decisions, findings and open items, each with author, reason and revision number. Simple login, so only members see a project. Isolation tests come first.
3. **Change tracker.** Ordinary code, no AI. It compares two versions of a spreadsheet and lists changed values, with formulas and stale cached values marked. It flags deck and write-up locations that still use old numbers.
4. **Folder helper.** A small program on each computer watches one project folder. It uploads saves as new versions, downloads newer versions, and warns when someone else has said they are editing the same file.
5. **Connector.** MCP tools over the real app: read state and changes since last look, read file values, add a log note, see and claim who is editing. A copy-paste brief for AIs without a connector.

Then the end-to-end test above.

## Out of scope for milestone 1

Screen capture, polished dashboard, billing, AI-based extraction, vector search, job queue infrastructure, Google Drive or other third-party drives.

## Known limits

- A chat AI decides for itself when to call a tool. It may not check Relay on every message, and users may need to say "check the project first." Step 1 measures this.
- Personal-plan connector support is taken from provider documentation and is not yet verified live. See `docs/ISSUES.md`.
