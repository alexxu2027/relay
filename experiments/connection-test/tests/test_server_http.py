"""End-to-end tests: a real MCP client talks to the server over Streamable HTTP.

This is the 'mock host' for CI. It proves the server works with a standard MCP client.
It does NOT prove that Claude, ChatGPT or any other host will connect (see docs/ISSUES.md).
"""

import asyncio
import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from relay_conntest import fixtures
from relay_conntest.server import build_server

TOKEN = "test-token-abcdefghijklmnopqrstuvwxyz"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    port = _free_port()
    log = tmp_path_factory.mktemp("var") / "calls.jsonl"
    mcp, project = build_server(TOKEN, public_host="example.trycloudflare.com", port=port, call_log=log)
    config = uvicorn.Config(mcp.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not srv.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield {"port": port, "project": project, "log": log}
    srv.should_exit = True
    thread.join(timeout=5)


def _url(server, token=TOKEN):
    return f"http://127.0.0.1:{server['port']}/{token}/mcp"


async def _with_session(url, fn):
    async with streamable_http_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


def _payload(result):
    assert not result.isError, result.content
    return json.loads(result.content[0].text)


def test_lists_expected_tools(server):
    async def go(s):
        return {t.name for t in (await s.list_tools()).tools}

    names = asyncio.run(_with_session(_url(server), go))
    assert names == {
        "list_projects",
        "get_project_context",
        "get_changes_since",
        "get_artifact_excerpt",
        "publish_finding",
    }


def test_read_and_write_round_trip(server):
    async def go(s):
        ctx = _payload(await s.call_tool("get_project_context", {"project_id": fixtures.PROJECT_ID}))
        pub = _payload(
            await s.call_tool(
                "publish_finding",
                {
                    "project_id": fixtures.PROJECT_ID,
                    "claim": "Deck slide 7 still shows the old $62 target.",
                    "rationale": "Model v2 target is $51.",
                    "idempotency_key": "e2e-1",
                },
            )
        )
        changes = _payload(
            await s.call_tool(
                "get_changes_since",
                {"project_id": fixtures.PROJECT_ID, "revision": ctx["project_revision"]},
            )
        )
        return ctx, pub, changes

    ctx, pub, changes = asyncio.run(_with_session(_url(server), go))
    assert ctx["project_revision"] >= fixtures.STARTING_REVISION
    assert pub["finding"]["status"] == "draft"
    assert [c["type"] for c in changes["changes"]] == ["finding.published"]


def test_unknown_project_returns_tool_error(server):
    async def go(s):
        return await s.call_tool("get_project_context", {"project_id": "not-yours"})

    result = asyncio.run(_with_session(_url(server), go))
    assert result.isError
    assert "not found" in result.content[0].text.lower()


def test_wrong_token_path_is_404(server):
    r = httpx.post(_url(server, token="wrong-token-abcdefghijklmnopqrstuv"), json={})
    assert r.status_code == 404


def test_unexpected_host_header_is_rejected(server):
    r = httpx.post(
        _url(server),
        headers={
            "Host": "evil.example.com",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
    )
    assert r.status_code in (400, 421)


def test_tunnel_host_header_is_accepted(server):
    r = httpx.post(
        _url(server),
        headers={
            "Host": "example.trycloudflare.com",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        },
    )
    assert r.status_code == 200, r.text


def test_calls_are_logged_without_content(server):
    text = server["log"].read_text(encoding="utf-8")
    assert "get_project_context" in text
    assert "$62" not in text and "Model v2" not in text
