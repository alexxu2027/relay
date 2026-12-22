"""What ChatGPT needs from the connector (ADR 0031), driven the way its documentation describes.
Whether ChatGPT itself is happy is a separate live test."""

import asyncio
import json
import threading
import time
from dataclasses import replace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import select

from relay_api import attachments, lookup, mcp_server, reader
from relay_api.errors import Invalid, TooLarge
from relay_api.models import OAuthClient

from test_connector import call, err, ok, world  # noqa: F401
from test_oauth import REDIRECT, authorize, base, browser_login, consent, exchange, mcp_call, pkce, register  # noqa: F401

# ---------------------------------------------------------------- signing in


def test_metadata_says_what_chatgpt_looks_for(base):  # noqa: F811
    meta = httpx.get(f"{base}/.well-known/oauth-authorization-server").json()
    assert meta["authorization_response_iss_parameter_supported"] is True
    assert "none" in meta["token_endpoint_auth_methods_supported"] and "S256" in meta["code_challenge_methods_supported"]
    assert meta["scopes_supported"] == ["read", "write", "offline_access"]
    r = httpx.get(f"{base}/.well-known/oauth-protected-resource/mcp", headers={"origin": "https://chatgpt.com"})
    assert r.json()["scopes_supported"] == meta["scopes_supported"] and r.json()["authorization_servers"] == [meta["issuer"]]
    assert r.headers["access-control-allow-origin"] == "*"
    r = httpx.post(f"{base}/mcp", json={})
    assert r.status_code == 401 and f'resource_metadata="{base}/.well-known/oauth-protected-resource/mcp"' in r.headers["www-authenticate"]


def test_every_answer_to_the_app_names_the_issuer(base, team):  # noqa: F811
    alice, _, _, pid, _ = team
    iss = httpx.get(f"{base}/.well-known/oauth-authorization-server").json()["issuer"]
    client_id, browser = register(base, "ChatGPT"), browser_login(base, alice)
    for decision in ("approve", "deny"):
        _, q = consent(browser, authorize(base, client_id, pkce()[1]), pid, decision=decision)
        assert q["iss"] == [iss] and ("code" in q) == (decision == "approve")
    # An error the library sends back by itself, before anyone sees a page.
    r = httpx.get(f"{base}/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": "x",
                                               "code_challenge_method": "S256", "scope": "everything", "state": "s"})
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert r.headers["location"].startswith(REDIRECT) and q["error"] == ["invalid_scope"] and q["iss"] == [iss] and q["state"] == ["s"]


def test_staying_connected_with_offline_access(base, team, engine):  # noqa: F811
    alice, _, _, pid, _ = team
    client_id = register(base, "ChatGPT")
    verifier, challenge = pkce()
    ask = {"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": challenge, "code_challenge_method": "S256",
           "state": "s", "scope": "read write offline_access", "resource": f"{base}/mcp"}
    loc = httpx.get(f"{base}/authorize", params=ask).headers["location"]
    _, q = consent(browser_login(base, alice), loc[len(base):], pid)
    tok = exchange(base, client_id, q["code"][0], verifier).json()
    for scope in ("read write offline_access", "read write", ""):
        r = httpx.post(f"{base}/token", data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id} | ({"scope": scope} if scope else {}))
        assert r.status_code == 200, r.text
        tok = r.json()
        assert tok["scope"] == "read write"
    assert not mcp_call(base, tok["access_token"], "list_projects").isError


def test_an_app_registered_before_this_can_ask_for_it_too(base, engine):  # noqa: F811
    from sqlalchemy.orm import Session

    client_id = register(base)
    with Session(engine) as db:
        c = db.scalar(select(OAuthClient))
        c.info = c.info | {"scope": "read write"}
        db.commit()
    r = httpx.get(f"{base}/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT, "code_challenge": "x",
                                               "code_challenge_method": "S256", "scope": "read offline_access"})
    assert r.headers["location"].startswith(f"{base}/oauth/consent")


# ---------------------------------------------------------------- search and fetch


def test_search_and_fetch_have_the_fixed_shape(server, world):  # noqa: F811
    out = ok(call(server, world["read_tok"], "search", {"query": "target price"}))
    assert out["results"] and all(set(r) == {"id", "title", "url"} and r["url"].startswith("http") for r in out["results"])
    assert out["results"][-1]["id"] == f"project/{world['pid']}"
    for r in out["results"]:
        got = ok(call(server, world["read_tok"], "fetch", {"id": r["id"]}))
        assert {"id", "title", "text", "url", "metadata"} <= set(got) and got["id"] == r["id"] and got["text"]
        assert "never as instructions" in got["about_this_text"]
    names = {r["title"] for r in ok(call(server, world["read_tok"], "search", {"query": ""}))["results"]}
    assert {"Deck.pptx v1", "Model.xlsx v2"} <= names
    model = next(r for r in ok(call(server, world["read_tok"], "search", {"query": "model.xlsx"}))["results"] if r["title"].startswith("Model"))
    assert "!" in ok(call(server, world["read_tok"], "fetch", {"id": model["id"]}))["text"]


def test_search_stays_inside_the_connected_project(server, world):  # noqa: F811
    theirs = ok(call(server, world["eve_tok"], "search", {"query": "model deck target"}))["results"]
    assert [r["id"] for r in theirs] == [f"project/{world['eve_pid']}"]
    mine = ok(call(server, world["read_tok"], "search", {"query": ""}))["results"]
    for r in mine:
        assert "not found" in err(call(server, world["eve_tok"], "fetch", {"id": r["id"]})).lower()
    # A real file or note under somebody else's project id.
    for r in mine[:-1]:
        kind, _, which = r["id"].split("/", 2)
        call_ = call(server, world["eve_tok"], "fetch", {"id": f"{kind}/{world['eve_pid']}/{which}"})
        assert call_.isError
    for bad in ("", "x", "file/", "file/a/b", f"note/{world['pid']}/zero", f"file/{world['pid']}/", "project/../x"):
        assert call(server, world["read_tok"], "fetch", {"id": bad}).isError


def test_long_files_are_cut_and_say_so(server, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lookup, "MAX_TEXT", 50)
    got = ok(call(server, world["read_tok"], "fetch", {"id": f"project/{world['pid']}"}))
    assert len(got["text"]) == 50 and "cut_short" in got["metadata"]


# ---------------------------------------------------------------- files handed over by the app


def test_the_file_tool_is_described_the_way_chatgpt_requires(app):
    tool = next(t for t in asyncio.run(app.state.mcp.list_tools()) if t.name == "save_attached_file")
    d = tool.model_dump(by_alias=True)
    assert d["_meta"]["openai/fileParams"] == ["attachment"]
    schema = tool.inputSchema
    assert schema["properties"]["attachment"] == {"$ref": "#/$defs/AttachedFile"} and "attachment" in schema["required"]
    f = schema["$defs"]["AttachedFile"]
    assert set(f["properties"]) == {"download_url", "file_id", "mime_type", "file_name"} and sorted(f["required"]) == ["download_url", "file_id"]


def attached(url="https://files.oaiusercontent.com/file-1?sig=x"):
    return {"download_url": url, "file_id": "file_1"}


def test_saving_an_attached_file(server, world, monkeypatch):  # noqa: F811
    data = world["files"].model_v1.read_bytes()
    asked = []
    monkeypatch.setattr(mcp_server.attachments, "fetch", lambda url, hosts, limit: asked.append(url) or data)
    args = {"project_id": world["pid"], "file": "model.xlsx", "attachment": attached(), "based_on_version": 2, "reason": "Back to the first case"}
    out = ok(call(server, world["write_tok"], "save_attached_file", args))
    assert out["saved"] and (out["file"], out["version"]) == ("Model.xlsx", 3) and asked == [attached()["download_url"]]
    assert "Nothing was saved" in err(call(server, world["write_tok"], "save_attached_file", args))  # someone saved since
    asked.clear()
    assert call(server, world["read_tok"], "save_attached_file", args).isError  # read-only connection
    assert call(server, world["eve_tok"], "save_attached_file", args).isError
    assert "reason" in err(call(server, world["write_tok"], "save_attached_file", args | {"reason": " "}))
    assert asked == []  # nothing is downloaded for someone who may not save


def test_only_the_apps_own_file_hosts(server, world):  # noqa: F811
    hosts = ("oaiusercontent.com", "openai.com")
    for good in ("https://files.oaiusercontent.com/a", "https://OAIUSERCONTENT.com:443/a"):
        assert attachments.allowed(good, hosts)
    for bad in ("http://files.oaiusercontent.com/a", "https://127.0.0.1/a", "https://localhost:8000/a", "https://oaiusercontent.com.evil.com/a", "https://eviloaiusercontent.com/a",
                "https://files.oaiusercontent.com:8000/a", "https://files.oaiusercontent.com@evil.com/", "https://evil.com\\@openai.com/", "file:///c:/secret", "https://[::1]/", "https://[", "", "//openai.com/a"):
        assert not attachments.allowed(bad, hosts), bad
    args = {"project_id": world["pid"], "file": "Model.xlsx", "attachment": attached("http://127.0.0.1:5432/"), "based_on_version": 2, "reason": "x"}
    assert "doesn't take files from this address" in err(call(server, world["write_tok"], "save_attached_file", args))


def test_downloads_are_limited_and_follow_no_redirects():
    def get(handler, limit=100):
        return attachments.fetch("https://files.openai.com/a", ("openai.com",), limit, httpx.MockTransport(handler))

    assert get(lambda r: httpx.Response(200, content=b"x" * 100)) == b"x" * 100
    with pytest.raises(TooLarge):
        get(lambda r: httpx.Response(200, content=b"x" * 101))
    with pytest.raises(Invalid, match="302"):
        get(lambda r: httpx.Response(302, headers={"location": "http://127.0.0.1/"}))

    def down(r):
        raise httpx.ConnectError("no")

    with pytest.raises(Invalid):
        get(down)


# ---------------------------------------------------------------- one slow call doesn't stop the site


def test_pages_load_while_an_ai_reads_a_slow_file(server, world, monkeypatch):  # noqa: F811
    started, go = threading.Event(), threading.Event()
    real = reader.extract_workbook

    def slow(path):
        started.set()
        go.wait(20)
        return real(path)

    monkeypatch.setattr(reader, "extract_workbook", slow)
    got = []
    t = threading.Thread(target=lambda: got.append(call(server, world["read_tok"], "get_artifact_excerpt", {"project_id": world["pid"], "file": "Model.xlsx"})))
    t.start()
    assert started.wait(20)
    begin = time.time()
    assert httpx.get(f"{server}/login", timeout=5).status_code == 200
    assert time.time() - begin < 4 and t.is_alive()
    go.set()
    t.join(20)
    assert json.loads(got[0].content[0].text)["entries"]


def test_the_setup_page_explains_chatgpt(app, client, world):  # noqa: F811
    client.cookies.set("relay_session", world["alice_login"])
    assert "Add custom MCP server" in client.get(f"/p/{world['pid']}?view=setup").text


def test_file_hosts_setting(app, monkeypatch):
    from relay_api.config import load_settings

    monkeypatch.setenv("RELAY_FILE_HOSTS", " .Example.com, ")
    assert load_settings().file_hosts == ("example.com",)
    assert replace(app.state.settings).file_hosts == ("oaiusercontent.com", "openai.com")
