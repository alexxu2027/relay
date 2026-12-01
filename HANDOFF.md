# Handoff

Read this first. Update it last. Applies to any person or AI working on this repo.

## Current state (2026-11-30)

- **Milestone 1, step 1 (connection test): built, not yet run live.**
  - `experiments/connection-test/` holds an MCP server with synthetic data and five tools. It has 25 automated tests, all passing (`uv run pytest`): 15 domain tests and 7 HTTP tests (one parametrized test runs 4 cases).
  - `docs/connection-test-checklist.md` is the live test script for the two pilot users.
  - `scripts/start-live-test.ps1` starts a temporary tunnel plus the server. A dry run on 2026-12-01 passed through the public tunnel using `scripts/smoke_client.py`: tools listed, read, write, write visible, wrong URL refused with 404. Shutdown was verified too: the tunnel was closed, the URL was dead and the port was free.
  - CI runs the test suite on GitHub on every push. The first run passed.
  - **No real AI app has connected yet.** That is the live test.
- **Build plan for the remaining no-human-testing work:** `docs/build-plan-m1.md` (chunks C0 to C7).
- **C1 change tracker: done.** `packages/artifacts`. It has 24 tests passing on generated synthetic files. On the synthetic Sphere set it finds exactly the 5 definite stale references, sends 2 ambiguous ones to review, and raises no false alarms. CLI: `uv run relay-diff`.
- C2 to C7 not started.
- Dev machine: PostgreSQL 17 runs as a Windows service on 127.0.0.1:5432. The superuser password is in the repo's ignored `.env`.

## Decisions made

See `docs/adr/`. Key ones: files are stored in Relay itself, not a third-party drive (0010). Milestone 1 is reordered around the two-person workflow (0011). The core is model-agnostic (0012). The test server has no login but uses a secret URL and fake data (0013). The repo is public (0014).

## Next

1. Run the live test session with both pilot users. Fill in the checklist results table and copy it into `docs/ISSUES.md` (resolve U1, U2, U3, U5).
2. Decide on step 2 login and hosting (D2, D3).
3. Step 2: app core (PostgreSQL, projects, members, file versions, project log), with isolation tests first.

## Open issues

See `docs/ISSUES.md`.
