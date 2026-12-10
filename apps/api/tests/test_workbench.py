"""The Workbench project page: notes and commands, the shared-session timeline, per-place
ticks on the out-of-date checklist, the live endpoint, and safe redirects."""

import re
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from relay_artifacts import synthetic

from test_web import _csrf, _project_id, _signup


@pytest.fixture
def files(tmp_path):
    return synthetic.build(tmp_path / "syn")


def _upload(c, pid, name, data, expected, note=""):
    page = c.get(f"/p/{pid}")
    r = c.post(f"/p/{pid}/files", data={"csrf": _csrf(page.text), "expected_version": str(expected), "note": note},
               files={"file": (name, data)}, follow_redirects=False)
    assert r.status_code == 303 and "err=" not in r.headers["location"], r.headers["location"]


def _post(c, pid, text_):
    page = c.get(f"/p/{pid}")
    return c.post(f"/p/{pid}/post", data={"csrf": _csrf(page.text), "text": text_}, follow_redirects=False)


@pytest.fixture
def sphere(app, files):
    """Alice's project with deck, write-up and model v1 to v2 (with a reason)."""
    c = TestClient(app)
    _signup(c, "alice")
    pid = _project_id(c, name="Sphere")
    _upload(c, pid, "Deck.pptx", files.deck.read_bytes(), 0)
    _upload(c, pid, "Writeup.docx", files.writeup.read_bytes(), 0)
    _upload(c, pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    _upload(c, pid, "Model.xlsx", files.model_v2.read_bytes(), 1, note="Cut base EBITDA: the new guidance is lower")
    return c, pid


def test_notes_and_commands(app):
    c = TestClient(app)
    _signup(c, "nina")
    pid = _project_id(c)
    assert "Start here" in c.get(f"/p/{pid}").text  # empty project explains the first steps

    r = _post(c, pid, "Heads up: I'm reworking the comps tab")
    assert "msg=Note" in r.headers["location"]
    r = _post(c, pid, "/decision Use 16x for the bull case")
    assert "Decision%20proposed" in r.headers["location"]
    r = _post(c, pid, "/question Do we include the FY2028 guidance?")
    r = _post(c, pid, "/nonsense hello")
    assert "err=Unknown%20command" in r.headers["location"]

    page = c.get(f"/p/{pid}").text
    assert "reworking the comps tab" in page and "proposed a decision" in page and "asked a question" in page
    log = c.get(f"/p/{pid}?view=log").text
    assert "Waiting for review (1)" in log  # the decision; notes and questions don't wait
    assert "reworking the comps tab" in log.split("Notes")[1]
    brief = c.get(f"/v1/projects/{pid}/context", headers={"x-csrf-token": c.cookies.get("relay_csrf") or ""}).json()["brief_markdown"]
    assert "## Recent notes from people" in brief and "reworking the comps tab" in brief


def test_ai_tokens_cannot_post_notes(team):
    alice, _, _, pid, _ = team
    tok = alice.access_token(pid, can_write=True)
    r = alice.client.post(f"/v1/projects/{pid}/log", json={"kind": "note", "text": "hi"}, headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


def test_timeline_shows_change_reason_and_check(sphere):
    c, pid = sphere
    page = c.get(f"/p/{pid}").text
    assert "saved a new version" in page and "v1 to v2" in page
    assert "Assumptions!C5" in page and "420" in page and "365" in page
    assert "Cut base EBITDA: the new guidance is lower" in page
    assert "5 place(s) still use the old numbers, and 2 need a person to check" in page
    assert "Deck.pptx slide 1 says" in page and "See all 7 in the checklist" in page


def test_ai_reads_show_as_caught_up(sphere, engine):
    c, pid = sphere
    with engine.begin() as conn:
        uid = conn.execute(text("select owner_id from projects where id = :p"), {"p": pid}).scalar()
        for _ in range(3):  # a burst of reads is one line
            conn.execute(text("insert into context_receipts (project_id, user_id, via, revision, at) values (:p, :u, 'connector', 1, now())"), {"p": pid, "u": uid})
    page = c.get(f"/p/{pid}").text
    assert page.count("caught up on the project") == 1
    assert "alice&#39;s AI" in page


def test_ticking_every_place_resolves_and_unticking_reopens(sphere):
    c, pid = sphere
    page = c.get(f"/p/{pid}").text
    model_id = re.search(r'href="/p/[0-9a-f-]+\?file=([0-9a-f-]+)&amp;tab=stale"', page).group(1)
    stale = c.get(f"/p/{pid}?file={model_id}&tab=stale").text
    forms = re.findall(r'action="(/p/[0-9a-f-]+/stale/[0-9a-f-]+)">\s*<input type="hidden" name="csrf" value="[^"]+"><input type="hidden" name="key" value="([^"]+)">', stale)
    assert len(forms) == 7 and "Out of date (7)" in stale
    csrf = _csrf(stale)
    import html as h
    for action, key in forms:
        r = c.post(action, data={"csrf": csrf, "key": h.unescape(key), "done": "true"}, follow_redirects=False,
                   headers={"referer": f"http://testserver/p/{pid}?file={model_id}&tab=stale"})
        assert "err=" not in r.headers["location"] and f"file={model_id}" in r.headers["location"]
    log = c.get(f"/p/{pid}?view=log").text
    assert "closed" in log and "all places fixed" in c.get(f"/p/{pid}").text
    assert "Out of date (" not in c.get(f"/p/{pid}?file={model_id}&tab=stale").text

    action, key = forms[0]
    c.post(action, data={"csrf": csrf, "key": h.unescape(key)})  # untick
    assert "Out of date (1)" in c.get(f"/p/{pid}?file={model_id}&tab=stale").text
    assert "reopened" in c.get(f"/p/{pid}").text

    r = c.post(action, data={"csrf": csrf, "key": "Deck.pptx|nowhere|$1", "done": "true"}, follow_redirects=False)
    assert "err=" in r.headers["location"]


def test_documents_show_their_own_stale_places(sphere):
    c, pid = sphere
    page = c.get(f"/p/{pid}").text
    deck_id = re.search(r'href="/p/[0-9a-f-]+\?file=([0-9a-f-]+)">\s*<span[^>]*>Deck.pptx', page).group(1)
    assert "out of date" in page.split("Deck.pptx")[1][:400]  # badge in the file list
    deck = c.get(f"/p/{pid}?file={deck_id}&tab=stale").text
    assert "Places in this file" in deck and "Writeup.docx para" not in deck.split('id="wb-inspector"')[1]


def test_outsiders_and_viewers(app, sphere):
    c, pid = sphere
    eve = TestClient(app)
    _signup(eve, "eve")
    assert eve.get(f"/p/{pid}/live").status_code == 404
    assert TestClient(app).get(f"/p/{pid}/live").status_code == 401
    page = eve.get(f"/p/{pid}")
    r = eve.post(f"/p/{pid}/post", data={"csrf": _csrf(page.text) if "csrf" in page.text else "", "text": "hi"}, follow_redirects=False)
    assert "err=" in r.headers["location"]


def test_live_stamp_changes_with_activity_but_not_with_page_views(sphere):
    c, pid = sphere
    s1 = c.get(f"/p/{pid}/live").json()["stamp"]
    c.get(f"/p/{pid}?view=setup")  # records a brief read by a person, which must not trigger refreshes
    assert c.get(f"/p/{pid}/live").json()["stamp"] == s1
    _post(c, pid, "new note")
    assert c.get(f"/p/{pid}/live").json()["stamp"] != s1


def test_return_address_ignores_other_sites(sphere):
    c, pid = sphere
    page = c.get(f"/p/{pid}")
    r = c.post(f"/p/{pid}/post", data={"csrf": _csrf(page.text), "text": "x"}, follow_redirects=False,
               headers={"referer": "https://evil.example.com/p/" + pid + "?view=log"})
    assert r.headers["location"].startswith(f"/p/{pid}?msg=")
    r = c.post(f"/p/{pid}/post", data={"csrf": _csrf(page.text), "text": "x"}, follow_redirects=False,
               headers={"referer": f"http://testserver/p/{uuid.uuid4()}?view=log"})
    assert r.headers["location"].startswith(f"/p/{pid}?msg=")


def test_log_view_summarizes_checks(sphere):
    c, pid = sphere
    log = c.get(f"/p/{pid}?view=log").text
    assert "Some files still quote old numbers after alice uploaded Model.xlsx v2." in log
    assert "still says $420m (now $365m)" not in log  # the long list lives in the checklist
