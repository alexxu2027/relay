"""End-to-end smoke test of a running Relay app through its public address.

    uv run python scripts/app_smoke.py https://<something>.trycloudflare.com

Uses only synthetic files and made-up accounts. Run it against a throwaway database
(scripts/start-app-tunnel.ps1 -Database relay_dryrun -Fresh), never the real one.
Each step prints PASS or FAIL; the exit code is the number of failures.

What it covers, all over HTTPS through the tunnel:
  health and readiness; sign-up and login (API and the web form, which checks the Secure
  cookie); projects and invites; uploads with the change check; the MCP connector with a
  header token (the milestone check: Alice's AI sees Bob's change and the stale deck);
  read-only and outsider tokens; OAuth discovery, registration, consent, code exchange,
  refresh and revoke without a client_secret; and the folder helper on two folders.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
import traceback
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from relay_artifacts import synthetic
from relay_sync.cli import main as sync_main

PASSWORD = "dry run password 42"
REDIRECT = "https://claude.ai/api/mcp/auth_callback"
results: list[tuple[str, bool, str]] = []


def step(name):
    def wrap(fn):
        try:
            detail = fn() or ""
            results.append((name, True, detail))
            print(f"PASS  {name}" + (f"  ({detail})" if detail else ""))
        except Exception as e:  # noqa: BLE001
            results.append((name, False, repr(e)))
            print(f"FAIL  {name}: {e!r}")
            traceback.print_exc(limit=2)
        return fn
    return wrap


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


class Person:
    def __init__(self, base, name):
        self.name = name
        self.email = f"{name.lower()}-{uuid.uuid4().hex[:8]}@example.com"
        self.http = httpx.Client(base_url=base, timeout=60)
        r = self.http.post("/v1/auth/signup", json={"email": self.email, "password": PASSWORD, "display_name": name})
        check(r.status_code == 201, f"signup {r.status_code} {r.text[:200]}")
        r = self.http.post("/v1/auth/login", json={"email": self.email, "password": PASSWORD})
        check(r.status_code == 200, f"login {r.status_code} {r.text[:200]}")
        self.http.headers["Authorization"] = f"Bearer {r.json()['token']}"

    def upload(self, pid, name, path, expected):
        r = self.http.post(f"/v1/projects/{pid}/files", files={"file": (name, Path(path).read_bytes())},
                           data={"expected_version": str(expected)})
        check(r.status_code in (200, 201), f"upload {name} {r.status_code} {r.text[:200]}")
        return r.json()

    def token(self, pid, can_write):
        r = self.http.post("/v1/tokens", json={"project_id": pid, "can_write": can_write, "name": "dry run"})
        check(r.status_code == 201, f"token {r.status_code} {r.text[:200]}")
        return r.json()["token"]


def mcp(base, token, tool=None, args=None):
    async def go():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
            async with streamable_http_client(f"{base}/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    if tool is None:
                        return sorted(t.name for t in (await s.list_tools()).tools)
                    return await s.call_tool(tool, args or {})
    return asyncio.run(go())


def ok(res):
    check(not res.isError, f"tool error: {res.content}")
    return json.loads(res.content[0].text)


def main(base: str) -> int:
    base = base.rstrip("/")
    check(base.startswith("https://"), "give the public https address")
    host = urlparse(base).netloc
    work = Path(tempfile.mkdtemp(prefix="relay-dryrun-"))
    files = synthetic.build(work / "synthetic")
    w: dict = {}

    @step("health and readiness through the tunnel")
    def _():
        check(httpx.get(f"{base}/health", timeout=30).status_code == 200, "health")
        r = httpx.get(f"{base}/ready", timeout=30)
        check(r.status_code == 200, f"ready {r.status_code} {r.text[:200]}")
        return r.text[:120]

    @step("three people sign up and log in (API)")
    def _():
        w["alice"], w["bob"], w["eve"] = (Person(base, n) for n in ("Alice", "Bob", "Eve"))

    @step("web login form over HTTPS sets a Secure session cookie")
    def _():
        b = httpx.Client(base_url=base, follow_redirects=False, timeout=60)
        page = b.get("/login")
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        r = b.post("/login", data={"csrf": csrf, "email": w["alice"].email, "password": PASSWORD, "next": "/"})
        check(r.status_code == 303, f"login form {r.status_code}")
        cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith("relay_session="))
        check("secure" in cookie.lower() and "httponly" in cookie.lower(), f"cookie flags: {cookie.split(';', 1)[1]}")
        home = b.get("/")
        check(home.status_code == 200 and "Alice" in home.text, "home page after login")
        w["alice_browser"] = b

    @step("project, invite link and Bob joins")
    def _():
        a, bob = w["alice"], w["bob"]
        r = a.http.post("/v1/projects", json={"name": "Dry run pitch (synthetic)"})
        check(r.status_code == 201, r.text)
        w["pid"] = pid = r.json()["project_id"]
        inv = a.http.post(f"/v1/projects/{pid}/invites", json={"role": "editor"}).json()["token"]
        check(bob.http.post(f"/v1/invites/{inv}/accept").status_code == 200, "accept")
        r = w["eve"].http.post("/v1/projects", json={"name": "Eve's own"})
        w["eve_pid"] = r.json()["project_id"]
        check(w["eve"].http.get(f"/v1/projects/{pid}/state").status_code == 404, "outsider must get 404")

    @step("uploads: deck and model v1 by Alice, model v2 by Bob")
    def _():
        a, bob, pid = w["alice"], w["bob"], w["pid"]
        a.upload(pid, "Deck.pptx", files.deck, 0)
        a.upload(pid, "Model.xlsx", files.model_v1, 0)
        bob.upload(pid, "Model.xlsx", files.model_v2, 1)
        stale = a.http.post(f"/v1/projects/{pid}/files", files={"file": ("Model.xlsx", b"stale")}, data={"expected_version": "1"})
        check(stale.status_code == 409, f"stale upload should be 409, got {stale.status_code}")

    @step("connector with a header token: tools listed")
    def _():
        w["read_tok"] = w["alice"].token(w["pid"], False)
        w["write_tok"] = w["bob"].token(w["pid"], True)
        tools = mcp(base, w["read_tok"])
        check(len(tools) == 7, tools)
        return ", ".join(tools)

    @step("milestone check: Alice's AI sees Bob's change and the stale deck")
    def _():
        brief = ok(mcp(base, w["read_tok"], "get_project_context", {"project_id": w["pid"]}))["brief_markdown"]
        check("Model.xlsx v2, uploaded by Bob" in brief, brief[:400])
        check("Deck.pptx slide 1 still says $420m (now $365m)" in brief, brief[:400])
        ch = ok(mcp(base, w["read_tok"], "get_file_changes", {"project_id": w["pid"], "file": "Model.xlsx"}))
        locs = {c["locator"]: (c["old_value"], c["new_value"]) for c in ch["analysis"]["changes"]}
        check(locs == {"Assumptions!C5": (420, 365), "Valuation!F20": (62, 51)}, locs)

    @step("read-only token cannot write; write token publishes a draft once")
    def _():
        args = {"project_id": w["pid"], "text": "Deck slide 1 is stale", "reason": "dry run", "idempotency_key": "dry-1"}
        check(mcp(base, w["read_tok"], "publish_finding", args).isError, "read-only write must fail")
        a1 = ok(mcp(base, w["write_tok"], "publish_finding", args))
        a2 = ok(mcp(base, w["write_tok"], "publish_finding", args))
        check(a1["status"] == "draft" and a1["id"] == a2["id"], f"replay should return the same draft: {a1} vs {a2}")
        diff = sorted(k for k in set(a1) | set(a2) if a1.get(k) != a2.get(k))  # expect ["replayed"]
        drafts = ok(mcp(base, w["read_tok"], "get_project_context", {"project_id": w["pid"], "include_drafts": True}))
        check("Deck slide 1 is stale" in drafts["brief_markdown"], "Alice's AI should see Bob's draft")
        return f"same draft id; fields that differ on replay: {diff or 'none'}"

    @step("outsider token cannot see the project; bad tokens get 401")
    def _():
        eve_tok = w["eve"].token(w["eve_pid"], True)
        res = mcp(base, eve_tok, "get_project_context", {"project_id": w["pid"]})
        check(res.isError, "Eve must not read Alice's project")
        hdr = {"Accept": "application/json, text/event-stream"}
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        r = httpx.post(f"{base}/mcp", json=body, headers=hdr, timeout=30)
        check(r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""), f"no token: {r.status_code}")
        r = httpx.post(f"{base}/mcp", json=body, headers=hdr | {"Authorization": "Bearer rly_a_forged"}, timeout=30)
        check(r.status_code == 401, f"forged: {r.status_code}")

    @step("connector accepts a claude.ai Origin and refuses an unknown one")
    def _():
        hdr = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {w['read_tok']}"}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "dry", "version": "0"}}}
        good = httpx.post(f"{base}/mcp", json=init, headers=hdr | {"Origin": "https://claude.ai"}, timeout=30)
        check(good.status_code == 200, f"claude.ai origin: {good.status_code} {good.text[:200]}")
        bad = httpx.post(f"{base}/mcp", json=init, headers=hdr | {"Origin": "https://evil.example"}, timeout=30)
        check(bad.status_code in (400, 403), f"unknown origin should be refused, got {bad.status_code}")

    @step("OAuth discovery names the public https address")
    def _():
        meta = httpx.get(f"{base}/.well-known/oauth-authorization-server", timeout=30).json()
        check(meta["issuer"].rstrip("/") == base, f"issuer {meta['issuer']}")
        check(meta["token_endpoint"].startswith(base), meta["token_endpoint"])
        pr = httpx.get(f"{base}/.well-known/oauth-protected-resource/mcp", timeout=30)
        if pr.status_code == 404:
            pr = httpx.get(f"{base}/.well-known/oauth-protected-resource", timeout=30)
        check(pr.status_code == 200 and base in pr.text, f"protected resource {pr.status_code}")

    @step("OAuth: register, sign in, consent, code exchange, connector call")
    def _():
        r = httpx.post(f"{base}/register", timeout=30, json={
            "redirect_uris": [REDIRECT], "client_name": "Dry run", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none"})
        check(r.status_code == 201, f"register {r.status_code} {r.text[:200]}")
        cid = w["client_id"] = r.json()["client_id"]
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        r = httpx.get(f"{base}/authorize", timeout=30, params={
            "response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "code_challenge": challenge,
            "code_challenge_method": "S256", "state": "dry", "scope": "read write", "resource": f"{base}/mcp"})
        check(r.status_code == 302 and r.headers["location"].startswith(f"{base}/oauth/consent?req="), f"authorize {r.status_code} {r.headers.get('location')}")
        path = r.headers["location"][len(base):]
        b = w["alice_browser"]
        page = b.get(path)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        req = parse_qs(urlparse(path).query)["req"][0]
        r = b.post("/oauth/consent", data={"csrf": csrf, "req": req, "decision": "approve", "project_id": w["pid"], "allow_write": "true"})
        check(r.status_code == 303 and r.headers["location"].startswith(REDIRECT), f"consent {r.status_code}")
        code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
        r = httpx.post(f"{base}/token", timeout=30, data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                                                          "client_id": cid, "code_verifier": verifier})
        check(r.status_code == 200, f"token {r.status_code} {r.text[:200]}")
        w["oauth"] = r.json()
        projects = ok(mcp(base, w["oauth"]["access_token"], "list_projects"))
        check("Dry run pitch" in json.dumps(projects), projects)

    @step("OAuth: refresh rotates; revoke works without a client_secret (U7)")
    def _():
        cid = w["client_id"]
        r = httpx.post(f"{base}/token", timeout=30, data={"grant_type": "refresh_token", "refresh_token": w["oauth"]["refresh_token"], "client_id": cid})
        check(r.status_code == 200, f"refresh {r.status_code} {r.text[:200]}")
        new = r.json()
        r = httpx.post(f"{base}/revoke", timeout=30, data={"token": new["refresh_token"], "client_id": cid})
        check(r.status_code == 200, f"revoke {r.status_code} {r.text[:200]}")
        r = httpx.post(f"{base}/token", timeout=30, data={"grant_type": "refresh_token", "refresh_token": new["refresh_token"], "client_id": cid})
        check(r.status_code == 400, f"revoked refresh should fail, got {r.status_code}")

    @step("folder helper: Alice's save reaches Bob's folder, and back")
    def _():
        a_dir, b_dir = work / "alice-folder", work / "bob-folder"
        sync_main(["init", str(a_dir), "--server", base, "--project", w["pid"], "--token", w["alice"].token(w["pid"], True)])
        sync_main(["init", str(b_dir), "--server", base, "--project", w["pid"], "--token", w["write_tok"]])
        sync_main(["sync", str(a_dir)])  # pulls the deck and model
        check((a_dir / "Model.xlsx").read_bytes() == files.model_v2.read_bytes(), "Alice got model v2")
        note = a_dir / "Notes.txt"
        note.write_text("from alice's folder", encoding="utf-8")
        old = time.time() - 120
        os.utime(note, (old, old))  # past the "still being written" wait
        sync_main(["sync", str(a_dir)])
        sync_main(["sync", str(b_dir)])
        check((b_dir / "Notes.txt").read_text(encoding="utf-8") == "from alice's folder", "Bob got Alice's note")
        (b_dir / "Notes.txt").write_text("bob replied", encoding="utf-8")
        os.utime(b_dir / "Notes.txt", (old + 60, old + 60))
        sync_main(["sync", str(b_dir)])
        sync_main(["sync", str(a_dir)])
        check(note.read_text(encoding="utf-8") == "bob replied", "Alice got Bob's reply")

    print()
    failed = [r for r in results if not r[1]]
    print(f"{len(results) - len(failed)} of {len(results)} steps passed against {host}")
    return len(failed)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
