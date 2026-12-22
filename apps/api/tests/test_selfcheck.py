"""Faults found by using Relay as people do (2026-12-22): staying in place after a form in a real
browser, odd input that crashed, clock times, file names that differ only in capitals, and errors
shown to people as raw data."""

import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from relay_api import services as svc

from test_connector import call, err, ok, world  # noqa: F401  (world is a fixture)
from test_web import _csrf, _project_id, _signup

BROWSER = {"accept": "text/html,application/xhtml+xml"}


@pytest.fixture
def person(app):
    c = TestClient(app, headers=BROWSER)
    _signup(c, "alice")
    return c, _project_id(c)


def _upload(c, pid, name, data, expected):
    return c.post(f"/p/{pid}/files", data={"csrf": _csrf(c.get(f"/p/{pid}").text), "expected_version": str(expected)},
                  files={"file": (name, data)}, follow_redirects=False).headers["location"]


def test_browsers_may_send_relay_its_own_address(person):
    # Returning to the same view and file after a form depends on the Referer header. The tests
    # that send one by hand can't notice a policy that tells real browsers to leave it out.
    c, pid = person
    assert c.get(f"/p/{pid}").headers["referrer-policy"] == "same-origin"


def test_after_an_invite_or_token_you_stay_in_setup(person):
    c, pid = person
    csrf = _csrf(c.get(f"/p/{pid}").text)
    for form in ("invite", "tokens"):
        r = c.get(f"/p/{pid}/{form}", follow_redirects=False)  # the address opened again
        assert r.status_code == 303 and r.headers["location"] == f"/p/{pid}?view=setup"
        r = c.post(f"/p/{pid}/post", data={"csrf": csrf, "text": "hi"}, headers={"referer": f"http://testserver/p/{pid}/{form}"}, follow_redirects=False)
        assert r.headers["location"].startswith(f"/p/{pid}?view=setup&msg=")


def test_clock_times_are_really_utc():
    new_york = timezone(timedelta(hours=-5))
    assert svc._utc_clock(datetime(2026, 12, 22, 0, 9, tzinfo=new_york)) == "05:09 UTC"


def test_names_that_differ_only_in_capitals_are_one_file(person):
    c, pid = person
    assert "msg=" in _upload(c, pid, "Model.xlsx", b"one", 0)
    assert "Nothing%20was%20saved" in _upload(c, pid, "model.xlsx", b"two", 0)
    assert "Model.xlsx%20v2" in _upload(c, pid, "MODEL.xlsx", b"two", 1)
    assert "model.xlsx" not in c.get(f"/p/{pid}").text


def test_odd_input_gets_a_plain_page_not_a_crash(person):
    c, pid = person
    csrf = _csrf(c.get(f"/p/{pid}").text)
    _upload(c, pid, "Model.xlsx", b"one", 0)
    fid = re.search(r"file=([0-9a-f-]{36})", c.get(f"/p/{pid}").text)[1]
    huge = 99999999999
    replies = {
        "NUL in a note": c.post(f"/p/{pid}/post", data={"csrf": csrf, "text": "a\x00b"}),
        "NUL in a project name": c.post("/projects", data={"csrf": csrf, "name": "a\x00"}),
        "huge version, download": c.get(f"/p/{pid}/files/{fid}/download?version={huge}"),
        "huge version, agree": c.post(f"/p/{pid}/files/{fid}/v/{huge}/agree", data={"csrf": csrf}),
        "version isn't a number": c.get(f"/p/{pid}/files/{fid}/download?version=abc"),
        "no file chosen": c.post(f"/p/{pid}/files", data={"csrf": csrf}),
        "no such page": c.get("/nope"),
        "odd form code": c.post(f"/p/{pid}/post", data={"csrf": "é", "text": "x"}),
        "odd form code, logout": c.post("/logout", data={"csrf": "é"}),
    }
    for what, r in replies.items():
        assert r.status_code < 500 and r.headers["content-type"].startswith("text/html"), (what, r.status_code, r.text[:200])
    # Programs still get JSON.
    r = c.get("/v1/projects/zzz/state", headers={"accept": "application/json"})
    assert r.headers["content-type"].startswith("application/json")


def test_first_time_visitor_gets_a_page_for_an_unknown_address(app):
    c = TestClient(app, headers=BROWSER)  # no cookies yet, so the page has to set one
    r = c.get("/nope")
    assert r.status_code == 404 and "no page at this address" in r.text
    assert c.get("/p/zzz/invite/zzz").status_code == 404


def test_connector_errors_never_show_internals(server, world):  # noqa: F811
    pid, tok = world["pid"], world["write_tok"]
    huge = 99999999999
    for tool, args in [
        ("get_changes_since", {"revision": 10**30}),
        ("get_file_changes", {"file": "Model.xlsx", "version": huge}),
        ("mark_places_checked", {"item_number": huge, "places": ["x"]}),
        ("publish_finding", {"text": "a\x00b", "reason": "r", "idempotency_key": "k"}),
    ]:
        text = err(call(server, tok, tool, {"project_id": pid, **args}))
        assert "can't store" in text and "SQL" not in text and "psycopg" not in text, (tool, text)


def test_a_connector_crash_is_reported_plainly(server, world, monkeypatch):  # noqa: F811
    def boom(*a, **k):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(svc, "get_context", boom)
    text = err(call(server, world["write_tok"], "get_project_context", {"project_id": world["pid"]}))
    assert "went wrong" in text and "secret" not in text
