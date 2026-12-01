# 0013. Connection-test server: no login, secret URL, fake data

**Status:** Accepted, 2026-11-30

**Context.** Step 1 checks whether personal AI plans can reach a remote MCP server, call read tools, and call a write tool. The spec requires OAuth for the real connector. The OAuth server choice is still open (spec G0-03), and building it before knowing whether connectors work at all would be wasted effort.

**Decision.** The test server has no login. Instead:
- It serves only invented data. Nothing real is ever loaded into it.
- Its MCP endpoint sits under a long random path token, so the URL is hard to guess.
- It is exposed only through a temporary tunnel that runs during test sessions. Tunnel use was approved by the owner on 2026-11-30.
- Writes go to an in-memory store with a size cap and to a local log for counting test results.
- It records each tool call (time, tool, success) without storing request contents beyond the fake notes.

**Consequences.** Results show whether the AI apps can connect and use tools, not whether OAuth works. OAuth compatibility remains open in `docs/ISSUES.md` and is tested before the real connector ships.

**This server must never be used with real data.**
