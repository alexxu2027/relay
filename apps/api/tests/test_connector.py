"""C4: the MCP connector, tested with a real MCP client over HTTP against a running server.
Live AI hosts (Claude etc.) are a separate human test (docs/connection-test-checklist.md)."""

import asyncio
import base64
import json

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from relay_api import filelinks, workbench
from relay_api import services as svc
from relay_artifacts import synthetic


@pytest.fixture
def world(app, tmp_path):
    """Alice owns a project with model v1->v2 and a deck; Bob is an editor; Eve is outside."""
    files = synthetic.build(tmp_path / "syn")
    out = {}
    with app.state.transaction() as db:
        users = {}
        for name in ("Alice", "Bob", "Eve"):
            svc.signup(db, f"{name.lower()}@example.com", "a long password", name)
            raw, _ = svc.login(db, f"{name.lower()}@example.com", "a long password", 1)
            users[name] = svc.authenticate(db, raw, "web")
        p = svc.create_project(db, users["Alice"], "Sphere pitch (synthetic)")
        raw_inv, _ = svc.create_invite(db, users["Alice"], p.id, "editor", 1)
        svc.accept_invite(db, users["Bob"], raw_inv)
        eve_p = svc.create_project(db, users["Eve"], "Eve's")
        st = app.state.storage
        hook = app.state.after_upload
        for who, name, path, exp in [
            ("Alice", "Deck.pptx", files.deck, 0),
            ("Alice", "Model.xlsx", files.model_v1, 0),
            ("Bob", "Model.xlsx", files.model_v2, 1),
        ]:
            r = svc.upload_version(db, st, users[who], p.id, name, path.read_bytes(), exp, None, 10**7)
            hook(db, users[who], p.id, r)
        out["pid"], out["eve_pid"] = str(p.id), str(eve_p.id)
        out["read_tok"], _ = svc.create_access_token(db, users["Alice"], p.id, "read", False, 30)
        out["write_tok"], wt = svc.create_access_token(db, users["Bob"], p.id, "write", True, 30)
        out["write_tok_id"] = str(wt.id)
        out["alice_session"] = users["Alice"].token
        out["alice_login"], _ = svc.login(db, "alice@example.com", "a long password", 1)
        out["eve_tok"], _ = svc.create_access_token(db, users["Eve"], eve_p.id, "eve", True, 30)
    out["files"] = files
    return out


def call(url, token, tool, args=None):
    async def go():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
            async with streamable_http_client(f"{url}/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    if tool is None:
                        return [t.name for t in (await s.list_tools()).tools]
                    res = await s.call_tool(tool, args or {})
                    return res

    return asyncio.run(go())


def ok(res):
    assert not res.isError, res.content
    return json.loads(res.content[0].text)


def err(res):
    assert res.isError
    return res.content[0].text


def test_tools_listed(server, world):
    assert set(call(server, world["read_tok"], None)) == {
        "list_projects", "get_project_context", "get_changes_since", "get_file_changes",
        "get_artifact_excerpt", "publish_finding", "claim_editing", "open_file", "save_file",
    }


def test_requests_without_a_valid_access_token_are_401(server, world):
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    hdr = {"Accept": "application/json, text/event-stream"}
    assert httpx.post(f"{server}/mcp", json=body, headers=hdr).status_code == 401
    assert httpx.post(f"{server}/mcp", json=body, headers=hdr | {"Authorization": "Bearer rly_a_forged"}).status_code == 401
    # A login session token is not a connector token.
    r = httpx.post(f"{server}/mcp", json=body, headers=hdr | {"Authorization": f"Bearer {world['alice_login']}"})
    assert r.status_code == 401
    assert "resource_metadata" in r.headers.get("www-authenticate", "")


def test_context_shows_what_collaborator_changed(server, world):
    """The core milestone check: Alice's AI learns what Bob changed without anyone forwarding anything."""
    ctx = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"]}))
    brief = ctx["brief_markdown"]
    assert "Model.xlsx v2, uploaded by Bob" in brief
    assert "Deck.pptx slide 1 still says $420m (now $365m)" in brief
    changes = ok(call(server, world["read_tok"], "get_file_changes", {"project_id": world["pid"], "file": "Model.xlsx"}))
    locs = {c["locator"]: (c["old_value"], c["new_value"]) for c in changes["analysis"]["changes"]}
    assert locs == {"Assumptions!C5": (420, 365), "Valuation!F20": (62, 51)}
    assert changes["uploaded_by"] == "Bob"


def test_excerpts(server, world):
    a = ok(call(server, world["read_tok"], "get_artifact_excerpt", {"project_id": world["pid"], "file": "model.xlsx", "locators": ["Assumptions!C5", "Nope!Z9"]}))
    assert a["entries"]["Assumptions!C5"]["value"] == 365 and a["missing_locators"] == ["Nope!Z9"]
    old = ok(call(server, world["read_tok"], "get_artifact_excerpt", {"project_id": world["pid"], "file": "Model.xlsx", "version": 1, "locators": ["Assumptions!C5"]}))
    assert old["entries"]["Assumptions!C5"]["value"] == 420 and old["is_current"] is False
    d = ok(call(server, world["read_tok"], "get_artifact_excerpt", {"project_id": world["pid"], "file": "Deck.pptx", "contains": "target"}))
    assert any("$62" in t for t in d["entries"].values())


def test_read_only_token_cannot_write(server, world):
    msg = err(call(server, world["read_tok"], "publish_finding", {"project_id": world["pid"], "text": "x", "reason": "y", "idempotency_key": "k1"}))
    assert "read-only" in msg


def test_publish_is_draft_idempotent_and_visible_to_the_other_person(server, world, app):
    args = {"project_id": world["pid"], "text": "Slide 7 still shows the old $62 target", "reason": "model v2", "idempotency_key": "n-1"}
    a = ok(call(server, world["write_tok"], "publish_finding", args))
    b = ok(call(server, world["write_tok"], "publish_finding", args))
    assert a["status"] == "draft" and a["via"] == "connector" and a["id"] == b["id"]
    with_drafts = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"], "include_drafts": True}))
    assert "[PROVISIONAL - not accepted] Slide 7 still shows the old $62 target" in with_drafts["brief_markdown"]
    without = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"]}))
    assert "Slide 7 still shows" not in without["brief_markdown"]


def test_foreign_project_is_not_found(server, world):
    msg = err(call(server, world["read_tok"], "get_project_context", {"project_id": world["eve_pid"]}))
    assert msg.endswith("Project not found.")
    projects = ok(call(server, world["eve_tok"], "list_projects"))["projects"]
    assert [p["project_id"] for p in projects] == [world["eve_pid"]]
    assert err(call(server, world["eve_tok"], "get_file_changes", {"project_id": world["pid"], "file": "Model.xlsx"})).endswith("Project not found.")


def test_revoked_token_stops_immediately(server, world, app):
    assert ok(call(server, world["write_tok"], "list_projects"))
    with app.state.transaction() as db:
        bob = svc.authenticate(db, world["write_tok"], "api")
        svc.revoke_access_token(db, bob, world["write_tok_id"])
    with pytest.raises(Exception):
        call(server, world["write_tok"], "list_projects")
    hdr = {"Accept": "application/json, text/event-stream", "Authorization": f"Bearer {world['write_tok']}"}
    assert httpx.post(f"{server}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=hdr).status_code == 401


def test_editing_claims_through_connector(server, world, app):
    ok(call(server, world["write_tok"], "claim_editing", {"project_id": world["pid"], "file": "Model.xlsx"}))
    with app.state.transaction() as db:
        alice = svc.authenticate(db, world["alice_login"], "web")
        aid = svc.get_state(db, alice, world["pid"])["files"][1]["artifact_id"]
        with pytest.raises(svc.Conflict):
            svc.claim_editing(db, alice, world["pid"], aid)
    ctx = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"]}))
    assert "being edited by Bob" in ctx["brief_markdown"]


def test_connector_cannot_accept_its_own_drafts(server, world):
    # There is no review tool, and the API refuses reviews from tokens (see test_access).
    assert "review" not in " ".join(call(server, world["write_tok"], None))


def test_web_pages_still_work_alongside_mcp_mount(server):
    r = httpx.get(f"{server}/login")
    assert r.status_code == 200 and "Log in" in r.text
    assert httpx.get(f"{server}/health").json() == {"status": "ok"}


# ------------------------------------------------------------------ files through the connector


def here(server, url):
    """Links name the configured base URL; the test server runs on a random port."""
    return server + url[url.index("/", len("https://")):]


def test_open_file_gives_a_working_link_and_inline_content(server, world):
    f = ok(call(server, world["read_tok"], "open_file", {"project_id": world["pid"], "file": "model.xlsx", "include_content": True}))
    assert f["file"] == "Model.xlsx" and f["version"] == 2 and f["is_current"] and f["uploaded_by"] == "Bob"
    want = world["files"].model_v2.read_bytes()
    assert base64.b64decode(f["content_base64"]) == want
    r = httpx.get(here(server, f["download_url"]))
    assert r.status_code == 200 and r.content == want and r.headers["x-relay-version"] == "2"
    old = ok(call(server, world["read_tok"], "open_file", {"project_id": world["pid"], "file": "Model.xlsx", "version": 1}))
    assert "content_base64" not in old and httpx.get(here(server, old["download_url"])).content == world["files"].model_v1.read_bytes()


def test_bad_or_tampered_links_are_dead(server, world):
    f = ok(call(server, world["read_tok"], "open_file", {"project_id": world["pid"], "file": "Model.xlsx"}))
    url = here(server, f["download_url"])
    body, sig = url.rsplit("/", 1)[1].split(".")
    forged = filelinks._b64(filelinks._unb64(body).replace(b'"v":2', b'"v":1'))
    for bad in (url + "x", url.rsplit("/", 1)[0] + "/" + forged + "." + sig, f"{server}/dl/nonsense"):
        assert httpx.get(bad).status_code == 404
    # An upload link is not a download link.
    up = ok(call(server, world["write_tok"], "save_file", {"project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "r"}))
    assert httpx.get(here(server, up["upload_url"]).replace("/ul/", "/dl/")).status_code == 404


def test_expired_link_is_dead(server, world, monkeypatch):
    f = ok(call(server, world["read_tok"], "open_file", {"project_id": world["pid"], "file": "Model.xlsx"}))
    real = filelinks.time.time
    monkeypatch.setattr(filelinks.time, "time", lambda: real() + 16 * 60)
    assert httpx.get(here(server, f["download_url"])).status_code == 404


def test_revoking_the_token_kills_its_links(server, world, app):
    f = ok(call(server, world["write_tok"], "open_file", {"project_id": world["pid"], "file": "Model.xlsx"}))
    up = ok(call(server, world["write_tok"], "save_file", {"project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "r"}))
    with app.state.transaction() as db:
        bob = svc.authenticate(db, world["write_tok"], "api")
        svc.revoke_access_token(db, bob, world["write_tok_id"])
    assert httpx.get(here(server, f["download_url"])).status_code == 404
    assert httpx.post(here(server, up["upload_url"]), content=b"x").status_code == 404


def test_save_inline_makes_a_version_with_the_reason_that_alice_sees(server, world, app):
    """The shared-session promise: Bob's AI saves, Alice's AI immediately sees the change and why."""
    data = base64.b64encode(world["files"].model_v1.read_bytes()).decode()
    reason = "Put revenue back to $420m: the $365m cut double-counted the churn adjustment."
    r = ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "model.xlsx", "based_on_version": 2, "reason": reason, "content_base64": data}))
    assert r["saved"] and r["file"] == "Model.xlsx" and r["version"] == 3 and "change_check" in r
    ctx = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"]}))
    assert "Model.xlsx v3" in ctx["brief_markdown"]
    ch = ok(call(server, world["read_tok"], "get_file_changes", {"project_id": world["pid"], "file": "Model.xlsx"}))
    assert ch["note"] == reason and ch["version"] == 3
    assert {c["locator"]: (c["old_value"], c["new_value"]) for c in ch["analysis"]["changes"]}["Assumptions!C5"] == (365, 420)
    with app.state.transaction() as db:
        alice = svc.authenticate(db, world["alice_login"], "web")
        tl = workbench.timeline(db, alice, world["pid"])
    card = [e for e in tl["entries"] if e["type"] == "version"][-1]
    assert card["version"] == 3 and card["who"]["label"] == "Bob's AI" and card["note"] == reason
    # Saving the same bytes again stores nothing new.
    again = ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 3, "reason": reason, "content_base64": data}))
    assert again["saved"] is False and again["version"] == 3


def test_save_through_upload_link_and_stale_base_is_refused(server, world):
    up = ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "Back to $420m revenue."}))
    url = here(server, up["upload_url"])
    r = httpx.post(url, content=world["files"].model_v1.read_bytes())
    assert r.status_code == 200 and r.json()["version"] == 3 and r.json()["saved"]
    # The same link can't overwrite a later change: it was for "based on v2".
    r2 = httpx.post(url, files={"file": ("Model.xlsx", world["files"].model_v2.read_bytes())})
    assert r2.status_code == 409 and r2.json()["details"]["current_version"] == 3
    # Inline save from a stale base fails the same way, and nothing is stored.
    msg = err(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "x",
        "content_base64": base64.b64encode(world["files"].model_v2.read_bytes()).decode()}))
    assert "current version is 3" in msg


def test_save_needs_write_access_and_a_reason(server, world):
    args = {"project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "x"}
    assert "read-only" in err(call(server, world["read_tok"], "save_file", args))
    assert "reason is required" in err(call(server, world["write_tok"], "save_file", args | {"reason": "  "}))
    assert "base64" in err(call(server, world["write_tok"], "save_file", args | {"content_base64": "%%%"}))
    assert err(call(server, world["eve_tok"], "save_file", args)).endswith("Project not found.")
    assert err(call(server, world["eve_tok"], "open_file", {"project_id": world["pid"], "file": "Model.xlsx"})).endswith("Project not found.")


def test_save_a_new_file(server, world):
    r = ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Notes.md", "based_on_version": 0, "reason": "Start a notes file.",
        "content_base64": base64.b64encode(b"# Notes\nRevenue is $365m.\n").decode()}))
    assert r["saved"] and r["version"] == 1
