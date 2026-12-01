# Connection test (milestone 1, step 1)

A small MCP server holding an invented project (a model, deck and write-up whose numbers changed between versions). It answers one question: **can people on personal AI plans connect their AI app to Relay, read project state and write a note back, with no API keys and no copy-paste?**

Synthetic data only. Never load real files into this server. See `docs/adr/0013-connection-test-server.md`.

## Tools

| Tool | What it does |
|---|---|
| `list_projects` | Lists the one demo project |
| `get_project_context` | Current files and versions, accepted decisions, open items, revision number. Drafts only on request. |
| `get_changes_since` | What changed after a given revision |
| `get_artifact_excerpt` | Values from the model, deck or write-up, any version |
| `publish_finding` | Adds a note as a draft for human review |

## Run the automated tests

```powershell
uv sync
uv run pytest
```

The tests use a standard MCP client in place of a real AI app. Passing them proves the server works. It does not prove that any AI app will connect; only the live test does.

## Run a live test session

1. Install cloudflared once: `winget install --id Cloudflare.cloudflared -e`
2. Run `.\scripts\start-live-test.ps1`. It prints a connector URL. The URL changes every session, and closing the window shuts everything down.
3. Optional check before testers join: `uv run python scripts/smoke_client.py <url>` should end with `SMOKE TEST PASSED`.
4. Each tester adds that URL as a custom connector in their AI app, then follows `docs/connection-test-checklist.md` in the repo root `docs` folder.
5. Tool calls are counted in `var/calls.jsonl` (tool name, time, success; no contents).
