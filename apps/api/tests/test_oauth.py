"""C6: OAuth for the connector, exercised the way an MCP host does it (discovery, dynamic
registration, browser consent, PKCE code exchange, refresh, revoke). Whether Claude itself
completes this flow is a separate live test."""

import asyncio
import base64
import hashlib
import json
import re
import secrets
import socket
import threading
import time
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from relay_api.config import load_settings
from relay_api.main import create_app

REDIRECT = "https://claude.ai/api/mcp/auth_callback"


@pytest.fixture
def base(engine, team, tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    settings = replace(load_settings(), database_url=str(engine.url), storage_dir=tmp_path / "st", base_url=url)
    app = create_app(settings, engine=engine)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    deadline = time.time() + 15
    while not srv.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield url
    srv.should_exit = True
    t.join(timeout=5)


def pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def register(base, name="Claude (test)"):
    r = httpx.post(f"{base}/register", json={
        "redirect_uris": [REDIRECT], "client_name": name, "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "token_endpoint_auth_method": "none",
    })
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def browser_login(base, user):
    b = httpx.Client(base_url=base, follow_redirects=False)
    page = b.get("/login")
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    r = b.post("/login", data={"csrf": csrf, "email": user.email, "password": "correct horse battery", "next": "/"})
    assert r.status_code == 303 and "relay_session" in b.cookies
    return b


def authorize(base, client_id, challenge, state="st-123"):
    r = httpx.get(f"{base}/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state, "scope": "read write", "resource": f"{base}/mcp",
    })
    assert r.status_code == 302, r.text
    loc = r.headers["location"]
    assert loc.startswith(f"{base}/oauth/consent?req=")
    return loc[len(base):]


def consent(browser, consent_path, project_id, allow_write=True, decision="approve"):
    page = browser.get(consent_path)
    assert page.status_code == 200, page.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    req = parse_qs(urlparse(consent_path).query)["req"][0]
    data = {"csrf": csrf, "req": req, "decision": decision, "project_id": project_id}
    if allow_write:
        data["allow_write"] = "true"
    r = browser.post("/oauth/consent", data=data)
    assert r.status_code == 303, r.text
    return urlparse(r.headers["location"]), parse_qs(urlparse(r.headers["location"]).query)


def exchange(base, client_id, code, verifier):
    return httpx.post(f"{base}/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": client_id, "code_verifier": verifier,
    })


def mcp_call(base, token, tool, args=None):
    async def go():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
            async with streamable_http_client(f"{base}/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return await s.call_tool(tool, args or {})

    return asyncio.run(go())


def full_flow(base, user, project_id, allow_write=True):
    client_id = register(base)
    verifier, challenge = pkce()
    browser = browser_login(base, user)
    loc, q = consent(browser, authorize(base, client_id, challenge), project_id, allow_write)
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == REDIRECT and q["state"] == ["st-123"]
    tok = exchange(base, client_id, q["code"][0], verifier)
    assert tok.status_code == 200, tok.text
    return client_id, verifier, q["code"][0], tok.json()


def test_discovery_metadata(base):
    meta = httpx.get(f"{base}/.well-known/oauth-authorization-server").json()
    assert meta["authorization_endpoint"] == f"{base}/authorize"
    assert meta["token_endpoint"] == f"{base}/token"
    assert meta["registration_endpoint"] == f"{base}/register"
    assert "S256" in meta["code_challenge_methods_supported"]
    pr = httpx.get(f"{base}/.well-known/oauth-protected-resource/mcp")
    assert pr.status_code == 200 and pr.json()["resource"] == f"{base}/mcp"


def test_full_flow_gives_project_scoped_token(base, team):
    alice, _, _, pid, _ = team
    other = alice.new_project("Alice's other project")
    _, _, _, tok = full_flow(base, alice, pid)
    assert tok["token_type"].lower() == "bearer" and tok["scope"] == "read write" and tok["refresh_token"]
    res = mcp_call(base, tok["access_token"], "list_projects")
    assert [p["project_id"] for p in json.loads(res.content[0].text)["projects"]] == [pid]
    assert mcp_call(base, tok["access_token"], "get_project_context", {"project_id": other}).isError
    pub = mcp_call(base, tok["access_token"], "publish_finding", {"project_id": pid, "text": "via oauth", "reason": "r", "idempotency_key": "o1"})
    assert json.loads(pub.content[0].text)["status"] == "draft"


def test_code_is_single_use_and_needs_the_right_verifier(base, team):
    alice, _, _, pid, _ = team
    client_id = register(base)
    verifier, challenge = pkce()
    _, q = consent(browser_login(base, alice), authorize(base, client_id, challenge), pid)
    code = q["code"][0]
    bad = exchange(base, client_id, code, "wrong-" + verifier)
    assert bad.status_code == 400
    good = exchange(base, client_id, code, verifier)
    assert good.status_code == 200
    again = exchange(base, client_id, code, verifier)
    assert again.status_code == 400 and again.json()["error"] == "invalid_grant"


def test_code_cannot_be_used_by_another_client(base, team):
    alice, _, _, pid, _ = team
    client_a, client_b = register(base, "A"), register(base, "B")
    verifier, challenge = pkce()
    _, q = consent(browser_login(base, alice), authorize(base, client_a, challenge), pid)
    assert exchange(base, client_b, q["code"][0], verifier).status_code == 400


def test_refresh_rotates_and_old_tokens_die(base, team):
    alice, _, _, pid, _ = team
    client_id, _, _, tok = full_flow(base, alice, pid)
    r = httpx.post(f"{base}/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["access_token"] != tok["access_token"] and new["refresh_token"] != tok["refresh_token"]
    assert not mcp_call(base, new["access_token"], "list_projects").isError
    old = httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                     headers={"Authorization": f"Bearer {tok['access_token']}", "Accept": "application/json, text/event-stream"})
    assert old.status_code == 401
    reuse = httpx.post(f"{base}/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert reuse.status_code == 400


def test_revoke_kills_access_and_refresh(base, team):
    alice, _, _, pid, _ = team
    client_id, _, _, tok = full_flow(base, alice, pid)
    # The MCP SDK's revocation request model requires a client_secret field even for public
    # clients, so an empty one is sent (see docs/ISSUES.md U7).
    r = httpx.post(f"{base}/revoke", data={"token": tok["access_token"], "client_id": client_id, "client_secret": ""})
    assert r.status_code == 200, r.text
    hdr = {"Authorization": f"Bearer {tok['access_token']}", "Accept": "application/json, text/event-stream"}
    assert httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=hdr).status_code == 401
    ref = httpx.post(f"{base}/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert ref.status_code == 400


def test_revoke_works_without_client_secret(base, team):
    """Public clients may omit client_secret on /revoke (RFC 7009). The SDK's model wrongly
    requires it; mcp_server._allow_revoke_without_secret fixes that (ISSUES U7)."""
    alice, _, _, pid, _ = team
    client_id, _, _, tok = full_flow(base, alice, pid)
    r = httpx.post(f"{base}/revoke", data={"token": tok["refresh_token"], "client_id": client_id})
    assert r.status_code == 200, r.text
    ref = httpx.post(f"{base}/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id})
    assert ref.status_code == 400


def test_deny_returns_access_denied(base, team):
    alice, _, _, pid, _ = team
    client_id = register(base)
    _, challenge = pkce()
    loc, q = consent(browser_login(base, alice), authorize(base, client_id, challenge), pid, decision="deny")
    assert q["error"] == ["access_denied"] and q["state"] == ["st-123"] and "code" not in q


def test_viewer_gets_read_only(base, team, make_user):
    alice, _, _, pid, _ = team
    vic = make_user("Vic")
    vic.join(alice.invite(pid, "viewer"))
    _, _, _, tok = full_flow(base, vic, pid, allow_write=True)
    assert tok["scope"] == "read"
    res = mcp_call(base, tok["access_token"], "publish_finding", {"project_id": pid, "text": "x", "reason": "y", "idempotency_key": "v1"})
    assert res.isError


def test_cannot_consent_to_someone_elses_project(base, team):
    alice, _, eve, pid, _ = team
    client_id = register(base)
    _, challenge = pkce()
    browser = browser_login(base, eve)
    path = authorize(base, client_id, challenge)
    page = browser.get(path)
    assert "Sphere pitch" not in page.text  # Alice's project is not offered
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    req = parse_qs(urlparse(path).query)["req"][0]
    r = browser.post("/oauth/consent", data={"csrf": csrf, "req": req, "decision": "approve", "project_id": pid})
    assert r.status_code == 404


def test_consent_requires_sign_in(base, team):
    client_id = register(base)
    _, challenge = pkce()
    path = authorize(base, client_id, challenge)
    r = httpx.get(f"{base}{path}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")


def test_unregistered_redirect_uri_is_refused(base):
    client_id = register(base)
    _, challenge = pkce()
    r = httpx.get(f"{base}/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": "https://evil.example.com/cb",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "s",
    })
    assert r.status_code == 400


def test_workspace_admin_connects_and_refresh_stops_after_demotion(base, team, make_user):
    """S6: a workspace admin with no project row can approve OAuth for the project and refresh;
    once demoted to member, the grant is revoked and refresh fails."""
    alice, bob, _, _, _ = team
    adam = make_user("Adam")
    wid = alice.post("/v1/workspaces", json={"name": "Team"}).json()["workspace_id"]
    tok = alice.post(f"/v1/workspaces/{wid}/invites", json={"role": "admin"}).json()["token"]
    assert adam.post(f"/v1/workspace-invites/{tok}/accept").status_code == 200
    pid = alice.post("/v1/projects", json={"name": "Team deal", "workspace_id": wid}).json()["project_id"]
    client_id, _, _, t = full_flow(base, adam, pid)
    r = httpx.post(f"{base}/token", data={"grant_type": "refresh_token", "refresh_token": t["refresh_token"], "client_id": client_id})
    assert r.status_code == 200, r.text
    new = r.json()
    adam_id = adam.get("/v1/me").json()["user_id"]
    assert alice.post(f"/v1/workspaces/{wid}/members/{adam_id}/role", json={"role": "member"}).status_code == 200
    r = httpx.post(f"{base}/token", data={"grant_type": "refresh_token", "refresh_token": new["refresh_token"], "client_id": client_id})
    assert r.status_code == 400
    old = httpx.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                     headers={"Authorization": f"Bearer {new['access_token']}", "Accept": "application/json, text/event-stream"})
    assert old.status_code == 401
