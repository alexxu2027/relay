# Architecture decision records

Each record states the decision, why it was made, and what would make us revisit it. Records 0001 to 0009 restate the proposals in `docs/spec/09_DECISIONS_RISKS_SOURCES.md` and are accepted as the baseline. Records from 0010 on are changes or additions made during implementation.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-spec-baseline.md) | Spec baseline (records 001 to 009 of the planning package) | Accepted |
| [0010](0010-standalone-file-storage.md) | Relay stores files itself; no third-party drive required | Accepted 2026-11-30 |
| [0011](0011-milestone-1-reorder.md) | Milestone 1 rebuilt around the two-person workflow | Accepted 2026-11-30 |
| [0012](0012-model-agnostic-core.md) | Model-agnostic core with a second-AI check | Accepted 2026-11-30 |
| [0013](0013-connection-test-server.md) | Connection-test server: no login, secret URL, fake data | Accepted 2026-11-30 |
| [0014](0014-public-repo.md) | Public repository; GTM document kept out | Accepted 2026-11-30 |
| [0015-0019](0015-0019-milestone-1-implementation.md) | Simple login; token-then-OAuth connector auth; server-rendered pages; project as isolation boundary; in-request change checks | Accepted 2026-11-30 |
| [0020-0024](0020-0024-scale-up.md) | S3-compatible storage; own backup format; in-memory rate limits; workspaces above projects (updates 0018); lock order for write access checks | Accepted 2026-12-02 |
| [0026](0026-archive-and-trash.md) | Archive, trash, and removal after 30 days | Accepted |
| [0027](0027-number-sources.md) | Where a document's numbers come from | Accepted |
| [0028](0028-ready-to-send.md) | The "ready to send" check | Accepted |
| [0029](0029-account-safety.md) | Two-step sign-in, password reset, confirmed emails | Accepted |
| [0030](0030-separate-file-reader.md) | Uploaded files are read in a separate process | Accepted |
| [0031](0031-chatgpt.md) | Working with ChatGPT | Accepted, live test open |
| [0032](0032-moved-rows.md) | Inserted rows, columns and renamed sheets in a model | Accepted |
| [0033](0033-numbers-in-pictures.md) | Numbers inside pictures, read by a connected AI | Accepted, live test open |
