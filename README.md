# Relay

Relay is a working name. It is a shared project layer for people who each use their own AI assistant. Each person keeps their own AI plan and app. Relay keeps the project's files, their version history, what changed, and a log of decisions in one place that any AI can read and write through an official connector (MCP) or a copy-paste brief.

**Status:** early. Nothing here is production software. Only synthetic test data is used.

## Where things are

| Path | What it is |
|---|---|
| `docs/spec/` | The original planning package (v0.1). The product spec. |
| `docs/milestone-1-plan.md` | The current plan for the first milestone. It changes the order of the spec; see ADR 0011. |
| `docs/adr/` | Architecture decision records. Every deviation from the spec is recorded here. |
| `docs/ISSUES.md` | Running list of open issues, blockers and unverified claims. |
| `HANDOFF.md` | Current state, read first and updated last by any person or AI working on this repo. |
| `experiments/connection-test/` | Step 1: a small MCP test server with fake data, used to check whether personal AI plans can reach Relay. |

## Development setup (Windows)

Tools: Git, Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js LTS and pnpm (later steps), PostgreSQL (from step 2), cloudflared (live connector tests only).

```powershell
winget install --id astral-sh.uv -e
cd experiments/connection-test
uv sync
uv run pytest
```

See `experiments/connection-test/README.md` for running the test server and the live test checklist.

## Rules for this repo

- No real project files, no personal data and no secrets in git. Use `.env` (ignored) and copy from `.env.example`.
- No paid services or production deployments without the owner's approval.
- No scraping of AI chat apps and no use of consumer AI login tokens. Connect only through official routes.
