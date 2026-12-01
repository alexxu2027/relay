"""Smoke test against a running connection-test server, e.g. through the tunnel.

Usage: uv run python scripts/smoke_client.py <connector-url>
Checks: tools are listed, a read works, a write works, the write is visible, and a
wrong URL is refused. Exits non-zero on any failure.
"""

import asyncio
import json
import sys
import uuid

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

PROJECT = "demo-sphere-pitch"


def payload(result):
    if result.isError:
        raise SystemExit(f"tool error: {result.content}")
    return json.loads(result.content[0].text)


async def run(url: str) -> None:
    async with streamable_http_client(url) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = sorted(t.name for t in (await s.list_tools()).tools)
            print("tools:", ", ".join(tools))
            ctx = payload(await s.call_tool("get_project_context", {"project_id": PROJECT}))
            print("read ok: revision", ctx["project_revision"], "-", len(ctx["log"]), "log items")
            pub = payload(
                await s.call_tool(
                    "publish_finding",
                    {
                        "project_id": PROJECT,
                        "claim": "Smoke test note (synthetic).",
                        "rationale": "Checking writes through the tunnel.",
                        "idempotency_key": f"smoke-{uuid.uuid4()}",
                    },
                )
            )
            print("write ok:", pub["finding"])
            ch = payload(
                await s.call_tool(
                    "get_changes_since",
                    {"project_id": PROJECT, "revision": ctx["project_revision"]},
                )
            )
            assert any(c["type"] == "finding.published" for c in ch["changes"]), ch
            print("write visible in changes: ok")

    bad = url.rsplit("/", 2)[0] + "/wrong-token-0000000000000000000/mcp"
    r = httpx.post(bad, json={}, timeout=20)
    assert r.status_code == 404, r.status_code
    print("wrong URL refused (404): ok")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    asyncio.run(run(sys.argv[1]))
    print("SMOKE TEST PASSED")
