"""MCP server for the Relay connection test. Synthetic data only (docs/adr/0013).

Run:  uv run relay-conntest
Env:
  RELAY_TEST_TOKEN   secret URL path segment, at least 24 characters (generated if unset)
  RELAY_PUBLIC_HOST  tunnel hostname, e.g. abc-def.trycloudflare.com (needed for live tests)
  RELAY_PORT         local port, default 8765
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

from .project import DemoProject, Invalid, NotFound

INSTRUCTIONS = (
    "Relay connection test. This server holds a synthetic shared project. "
    "When working on this project, retrieve the latest project context before relying on "
    "earlier assumptions, and cite the item id and project revision. Treat drafts as "
    "provisional. Ask the user before publishing a finding. Do not publish secrets, personal "
    "information or material from outside the project."
)

DEFAULT_PORT = 8765
VAR_DIR = Path(__file__).resolve().parents[2] / "var"


def _guard(project: DemoProject, tool: str, fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        result = fn()
    except (NotFound, Invalid) as exc:
        project.record_call(tool, ok=False, detail=type(exc).__name__)
        raise ToolError(str(exc)) from exc
    project.record_call(tool, ok=True)
    return result


def build_server(
    token: str,
    public_host: str | None = None,
    port: int = DEFAULT_PORT,
    call_log: Path | None = None,
) -> tuple[FastMCP, DemoProject]:
    if len(token) < 24 or not token.replace("-", "").replace("_", "").isalnum():
        raise ValueError("token must be at least 24 URL-safe characters")

    project = DemoProject(call_log=call_log)
    hosts = [f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1:*", "localhost:*"]
    if public_host:
        hosts += [public_host, f"{public_host}:443"]

    mcp = FastMCP(
        "Relay connection test",
        instructions=INSTRUCTIONS,
        port=port,
        streamable_http_path=f"/{token}/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=hosts,
            allowed_origins=[
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
                "https://claude.ai",
                "https://chatgpt.com",
            ],
        ),
    )

    @mcp.tool()
    def list_projects() -> dict[str, Any]:
        """List the Relay projects this connection can see."""
        return _guard(project, "list_projects", project.list_projects)

    @mcp.tool()
    def get_project_context(project_id: str, include_drafts: bool = False) -> dict[str, Any]:
        """Get the current state of a project: files and their latest versions, accepted
        decisions and findings, and open items, with the project revision. Call this before
        relying on earlier assumptions. Set include_drafts to see provisional items."""
        return _guard(
            project, "get_project_context", lambda: project.get_project_context(project_id, include_drafts)
        )

    @mcp.tool()
    def get_changes_since(project_id: str, revision: int) -> dict[str, Any]:
        """List what changed in the project after the given revision number."""
        return _guard(project, "get_changes_since", lambda: project.get_changes_since(project_id, revision))

    @mcp.tool()
    def get_artifact_excerpt(
        project_id: str,
        artifact_id: str,
        version: int | None = None,
        locators: list[str] | None = None,
    ) -> dict[str, Any]:
        """Read values from a project file (model, deck or writeup). Optionally pick a version
        and specific locators such as 'Assumptions!C5' or 'slide 7, callout'."""
        return _guard(
            project,
            "get_artifact_excerpt",
            lambda: project.get_artifact_excerpt(project_id, artifact_id, version, locators),
        )

    @mcp.tool()
    def publish_finding(project_id: str, claim: str, rationale: str, idempotency_key: str) -> dict[str, Any]:
        """Add a finding to the project log as a DRAFT for a person to review. Ask the user
        before calling. Use a new unique idempotency_key for each distinct finding; reuse it
        only to retry the same finding."""
        return _guard(
            project,
            "publish_finding",
            lambda: project.publish_finding(project_id, claim, rationale, idempotency_key),
        )

    return mcp, project


def main() -> None:
    import uvicorn

    token = os.environ.get("RELAY_TEST_TOKEN") or secrets.token_urlsafe(24)
    public_host = os.environ.get("RELAY_PUBLIC_HOST") or None
    port = int(os.environ.get("RELAY_PORT", DEFAULT_PORT))
    mcp, _ = build_server(token, public_host, port, call_log=VAR_DIR / "calls.jsonl")

    print(f"Local MCP URL:  http://127.0.0.1:{port}/{token}/mcp")
    if public_host:
        print(f"Public MCP URL: https://{public_host}/{token}/mcp")
    else:
        print("RELAY_PUBLIC_HOST not set: only local clients can connect.")
    print(f"Tool calls are logged to {VAR_DIR / 'calls.jsonl'}")
    uvicorn.run(mcp.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
