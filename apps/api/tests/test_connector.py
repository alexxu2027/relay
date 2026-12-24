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
from relay_api import accounts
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
            raw, _ = accounts.login(db, f"{name.lower()}@example.com", "a long password", 1)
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
        out["alice_login"], _ = accounts.login(db, "alice@example.com", "a long password", 1)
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
        "search", "fetch", "save_attached_file",
        "list_projects", "get_project_context", "get_changes_since", "get_file_changes",
        "get_artifact_excerpt", "publish_finding", "claim_editing", "open_file", "save_file", "mark_places_checked", "agree_with_save", "trace_numbers", "check_ready_to_send", "open_picture", "save_picture_numbers",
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
    assert "Model.xlsx v2, saved by Bob" in brief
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
    without = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"]}))["brief_markdown"]
    # Without drafts, a teammate's draft shows only as something waiting on you, marked as a draft.
    lines = [line for line in without.splitlines() if "Slide 7 still shows" in line]
    assert lines and all(line.startswith("- Waiting on you: draft finding #") for line in lines)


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
    res = call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "x",
        "content_base64": base64.b64encode(world["files"].model_v2.read_bytes()).decode()})
    msg = err(res)
    assert "Nothing was saved" in msg and "Model.xlsx v3" in msg and "attached here" in msg
    # The refusal hands back v3 itself, so the AI can redo its edit without opening it again.
    latest = json.loads(res.content[1].text)["latest"]
    v3 = ok(call(server, world["read_tok"], "open_file", {"project_id": world["pid"], "file": "Model.xlsx", "include_content": True}))
    assert latest["version"] == 3 and latest["content_base64"] == v3["content_base64"]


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


# ------------------------------------------------------------------ agree or discuss on AI saves


def _alice_decision(app, world, text_="Use the new guidance ($365m) as the base case"):
    with app.state.transaction() as db:
        alice = svc.authenticate(db, world["alice_login"], "web")
        return svc.add_log_item(db, alice, world["pid"], "decision", text_)["number"]


def test_ai_save_can_replace_a_draft_and_a_teammate_agreeing_sets_it_aside(server, world, app):
    n = _alice_decision(app, world)
    reason = "Guidance looks conservative given Q3 margins, so base EBITDA goes back to $420m."
    r = ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": reason, "replaces": [n],
        "content_base64": base64.b64encode(world["files"].model_v1.read_bytes()).decode()}))
    assert r["replaces"] == [f"#{n}"] and "agree" in r["message"]

    brief = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"], "include_drafts": True}))["brief_markdown"]
    assert f'Model.xlsx v3, saved by Bob\'s AI' in brief and f'Why: "{reason}"' in brief
    assert "No teammate has agreed yet" in brief and f"Says it replaces #{n}" in brief
    assert "[Model.xlsx v3 says it replaces this; not yet agreed]" in brief

    with app.state.transaction() as db:
        alice = svc.authenticate(db, world["alice_login"], "web")
        tl = workbench.timeline(db, alice, world["pid"])
        card = [e for e in tl["entries"] if e["type"] == "version"][-1]
        assert card["can_agree"] and card["replaces"][0]["number"] == n and card["agreed"] == []
        draft = [e for e in tl["entries"] if e.get("number") == n][0]
        assert draft["replaced_by"] == {"name": "Model.xlsx", "version": 3, "agreed": False}
        assert workbench.navigation(db, alice, world["pid"])["waiting_on_you"] == 1  # the AI save

        aid = card["artifact_id"]
        out = svc.agree_version(db, alice, world["pid"], aid, 3)
        assert out["agreed"] == ["Alice"]
        assert svc.agree_version(db, alice, world["pid"], aid, 3)["agreed"] == ["Alice"]  # twice is harmless
        item = [i for i in svc.list_log(db, alice, world["pid"]) if i["number"] == n][0]
        assert item["status"] == "rejected" and item["review_reason"] == "Replaced by Model.xlsx v3"
        tl = workbench.timeline(db, alice, world["pid"])
        lines = [e["text"] for e in tl["entries"] if e["type"] == "line"]
        assert "Alice agreed with Model.xlsx v3" in lines and f"set aside decision #{n}: replaced by Model.xlsx v3" in lines
        assert workbench.navigation(db, alice, world["pid"])["waiting_on_you"] == 0

    brief = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"]}))["brief_markdown"]
    assert "Agreed by Alice" in brief and "No teammate has agreed yet" not in brief


def test_who_can_agree(server, world, app):
    ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "r",
        "content_base64": base64.b64encode(world["files"].model_v1.read_bytes()).decode()}))
    with app.state.transaction() as db:
        aid = svc.get_state(db, svc.authenticate(db, world["alice_login"], "web"), world["pid"])["files"][1]["artifact_id"]
        with pytest.raises(svc.Forbidden):  # a read-only connection can't agree
            svc.agree_version(db, svc.authenticate(db, world["read_tok"], "connector"), world["pid"], aid, 3)
        bob_raw, _ = accounts.login(db, "bob@example.com", "a long password", 1)
        bob = svc.authenticate(db, bob_raw, "web")
        with pytest.raises(svc.Forbidden):
            svc.agree_version(db, bob, world["pid"], aid, 2)  # a version Bob uploaded himself needs a teammate
        # D4: Bob may confirm his own AI's save. It shows as his confirmation, not a teammate's agreement.
        def card():
            return next(e for e in workbench.timeline(db, bob, world["pid"])["entries"] if e.get("type") == "version" and e["version"] == 3)
        assert card()["can_agree"] and card()["mine"] and not card()["confirmed"]
        r = svc.agree_version(db, bob, world["pid"], aid, 3)
        assert not card()["can_agree"] and card()["confirmed"] == "Bob"
        assert r["agreed"] == [] and "Teammates still see it as waiting" in r["message"]
        f = next(f for f in svc.get_state(db, bob, world["pid"])["files"] if f["name"] == "Model.xlsx")
        assert f["confirmed_by_saver"] and f["agreed_by"] == []
        brief = svc.get_context(db, svc.authenticate(db, world["alice_login"], "web"), world["pid"])["brief_markdown"]
        assert "No teammate has agreed yet (Bob confirmed it)" in brief
        assert "Waiting on you: agree with or discuss Model.xlsx v3" in brief  # still waits on Alice
        eve_raw, _ = accounts.login(db, "eve@example.com", "a long password", 1)
        with pytest.raises(svc.NotFound):
            svc.agree_version(db, svc.authenticate(db, eve_raw, "web"), world["pid"], aid, 3)


def test_replaces_must_name_real_items_and_is_checked_before_saving(server, world, app):
    args = {"project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "r", "replaces": [99],
            "content_base64": base64.b64encode(world["files"].model_v1.read_bytes()).decode()}
    assert "#99 is not a decision" in err(call(server, world["write_tok"], "save_file", args))
    assert "#99 is not a decision" in err(call(server, world["write_tok"], "save_file", {k: v for k, v in args.items() if k != "content_base64"}))
    assert ok(call(server, world["read_tok"], "open_file", {"project_id": world["pid"], "file": "Model.xlsx"}))["version"] == 2


def test_upload_link_carries_replaces(server, world, app):
    n = _alice_decision(app, world)
    up = ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "r", "replaces": [n]}))
    r = httpx.post(here(server, up["upload_url"]), content=world["files"].model_v1.read_bytes())
    assert r.status_code == 200 and r.json()["replaces"] == [f"#{n}"]


def test_discuss_a_version_on_the_page(server, world, app):
    ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "Back to $420m.",
        "content_base64": base64.b64encode(world["files"].model_v1.read_bytes()).decode()}))
    c = httpx.Client(base_url=server, cookies={"relay_session": world["alice_login"]}, follow_redirects=False)
    page = c.get(f"/p/{world['pid']}").text
    assert "/v/3/agree" in page and "Discuss" in page and "waiting on teammates" not in page
    import re as _re
    csrf = _re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    aid = _re.search(r'name="about_file" value="([^"]+)"', page).group(1)
    r = c.post(f"/p/{world['pid']}/post", data={"csrf": csrf, "text": "Why not wait for Q4?", "about_file": aid, "about_version": "3"},
               headers={"referer": f"{server}/p/{world['pid']}"})
    assert r.status_code == 303 and "err=" not in r.headers["location"], r.headers["location"]
    page = c.get(f"/p/{world['pid']}").text
    assert "Discuss (1)" in page and "on <a" in page and "Model.xlsx v3</a>" in page and "Why not wait for Q4?" in page
    brief = ok(call(server, world["read_tok"], "get_project_context", {"project_id": world["pid"]}))["brief_markdown"]
    assert "Why not wait for Q4?" in brief
    r = c.post(f"/p/{world['pid']}/post", data={"csrf": csrf, "text": "x", "about_file": aid, "about_version": "9"},
               headers={"referer": f"{server}/p/{world['pid']}"})
    assert "err=" in r.headers["location"]
    r = c.post(f"/p/{world['pid']}/files/{aid}/v/3/agree", data={"csrf": csrf}, headers={"referer": f"{server}/p/{world['pid']}"})
    assert "err=" not in r.headers["location"] and "agreed by Alice" in c.get(f"/p/{world['pid']}").text


def test_ai_marks_places_checked_after_asking(server, world):
    """The AI ticks a 'needs a person' place once the user has looked at it; the person never
    leaves the chat. A read-only connection can't tick."""
    ctx = ok(call(server, world["write_tok"], "get_project_context", {"project_id": world["pid"]}))
    item = next(i for i in ctx["items"] if i.get("open_places"))
    review = [p for p in item["open_places"] if p["needs_a_person"]]
    assert review and all(p["key"] and p["says"] for p in review)
    msg = err(call(server, world["read_tok"], "mark_places_checked", {"project_id": world["pid"], "item_number": item["number"], "places": [review[0]["key"]]}))
    assert "read-only" in msg
    r = ok(call(server, world["write_tok"], "mark_places_checked", {"project_id": world["pid"], "item_number": item["number"], "places": [review[0]["key"]]}))
    assert r["message"].startswith(f"Marked 1 place on #{item['number']} as checked.")
    assert review[0]["key"] not in {p["key"] for p in r["open_places"]}
    events = ok(call(server, world["read_tok"], "get_changes_since", {"project_id": world["pid"], "revision": 0}))["events"]
    assert any(e["summary"].startswith("Bob's AI fixed Deck.pptx") for e in events)
    assert "is not an out-of-date checklist" in err(call(server, world["write_tok"], "mark_places_checked", {"project_id": world["pid"], "item_number": 99, "places": ["x"]}))


def test_ai_agrees_with_a_teammates_save_after_the_user_says_so(server, world, app):
    """D5 (2026-12-11): once the user says they agree in chat, their AI records it, labeled."""
    ok(call(server, world["write_tok"], "save_file", {
        "project_id": world["pid"], "file": "Model.xlsx", "based_on_version": 2, "reason": "Q3 cut.",
        "content_base64": base64.b64encode(world["files"].model_v1.read_bytes()).decode()}))
    with app.state.transaction() as db:
        alice = svc.authenticate(db, world["alice_login"], "web")
        alice_ai, _ = svc.create_access_token(db, alice, world["pid"], "alice ai", True, 30)
    r = ok(call(server, alice_ai, "agree_with_save", {"project_id": world["pid"], "file": "Model.xlsx", "version": 3}))
    assert r["agreed"] == ["Alice"] and "through your AI" in r["message"]
    with app.state.transaction() as db:
        bob_raw, _ = accounts.login(db, "bob@example.com", "a long password", 1)
        bob = svc.authenticate(db, bob_raw, "web")
        brief = svc.get_context(db, bob, world["pid"])["brief_markdown"]
        assert "Agreed by Alice (through their AI)" in brief
        card = next(e for e in workbench.timeline(db, bob, world["pid"])["entries"] if e.get("type") == "version" and e["version"] == 3)
        assert card["agreed"] == ["Alice through their AI"]
        assert any("Alice agreed with Model.xlsx v3 through their AI" in e["summary"] for e in svc.events_since(db, bob, world["pid"], 0, 200)["events"])
        f = next(f for f in svc.get_state(db, bob, world["pid"])["files"] if f["name"] == "Model.xlsx")
        assert f["agreed_through_ai"] == ["Alice"]
