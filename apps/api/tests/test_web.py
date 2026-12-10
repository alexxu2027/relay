"""Web pages: sign up, projects, invites, review, CSRF and escaping."""

import re

from fastapi.testclient import TestClient


def _csrf(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def _signup(client: TestClient, name: str, next_url: str = "/") -> None:
    page = client.get(f"/signup?next={next_url}")
    r = client.post(
        "/signup",
        data={"csrf": _csrf(page.text), "email": f"{name}@example.com", "password": "a long password", "display_name": name, "next": next_url},
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    assert "relay_session" in client.cookies


def _project_id(client: TestClient, name="Web pitch") -> str:
    home = client.get("/")
    r = client.post("/projects", data={"csrf": _csrf(home.text), "name": name}, follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"].split("/p/")[1].split("?")[0]


def test_home_redirects_to_login(app):
    c = TestClient(app)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_full_two_person_flow_in_browser(app):
    alice, bob = TestClient(app), TestClient(app)
    _signup(alice, "alice")
    pid = _project_id(alice)

    page = alice.get(f"/p/{pid}")
    assert page.status_code == 200 and "Web pitch" in page.text
    r = alice.post(f"/p/{pid}/invite", data={"csrf": _csrf(page.text), "role": "editor"})
    link = re.search(r"(http://[^<\s]+/invite/(rly_i_[\w-]+))", r.text)
    assert link
    invite_path = f"/invite/{link.group(2)}"

    # Bob opens the link logged out, signs up, and joins.
    assert "Create an account" in bob.get(invite_path).text
    _signup(bob, "bob", next_url=invite_path)
    inv = bob.get(invite_path)
    r = bob.post(invite_path, data={"csrf": _csrf(inv.text)}, follow_redirects=False)
    assert r.status_code == 303 and f"/p/{pid}" in r.headers["location"]

    # Bob uploads a file and adds a draft finding; Alice accepts it.
    page = bob.get(f"/p/{pid}")
    bob.post(f"/p/{pid}/files", data={"csrf": _csrf(page.text), "expected_version": "0", "note": "first cut"}, files={"file": ("Model.xlsx", b"v1")})
    bob.post(f"/p/{pid}/log", data={"csrf": _csrf(page.text), "kind": "finding", "text": "Slide 7 shows the old target", "reason": "model v2"})
    page = alice.get(f"/p/{pid}")
    assert "Model.xlsx" in page.text and "waiting on you" in page.text  # shown in the shared session
    log = alice.get(f"/p/{pid}?view=log")
    assert "Waiting for review (1)" in log.text
    item_id = re.search(rf"/p/{pid}/log/([0-9a-f-]+)/review", log.text).group(1)
    r = alice.post(f"/p/{pid}/log/{item_id}/review", data={"csrf": _csrf(log.text), "action": "accept", "expected_revision": "1"},
                   headers={"referer": f"http://testserver/p/{pid}?view=log"}, follow_redirects=False)
    assert r.headers["location"].startswith(f"/p/{pid}?view=log")  # back to the view you were on
    assert "Waiting for review" not in alice.get(f"/p/{pid}?view=log").text
    setup = alice.get(f"/p/{pid}?view=setup").text
    assert "Slide 7 shows the old target" in setup.split('id="brief"')[1]  # now in the context brief


def test_forms_without_csrf_are_rejected(app):
    c = TestClient(app)
    _signup(c, "carol")
    pid = _project_id(c)
    r = c.post(f"/p/{pid}/log", data={"csrf": "wrong", "text": "x"}, follow_redirects=False)
    assert r.status_code == 303 and "err=" in r.headers["location"]
    assert "Nothing recorded yet" in c.get(f"/p/{pid}?view=log").text
    # JSON API with only the cookie (no bearer) also needs the CSRF header.
    assert c.post(f"/v1/projects/{pid}/log", json={"text": "x"}).status_code == 401


def test_user_content_is_escaped(app):
    c = TestClient(app)
    _signup(c, "dave")
    pid = _project_id(c, name="<b>bold</b>")
    page = c.get(f"/p/{pid}")
    c.post(f"/p/{pid}/log", data={"csrf": _csrf(page.text), "text": "<script>alert(1)</script>", "accept_now": "true"})
    html = c.get(f"/p/{pid}").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "<b>bold</b>" not in html


def test_outsider_sees_not_found_page(app):
    owner, other = TestClient(app), TestClient(app)
    _signup(owner, "erin")
    pid = _project_id(owner)
    _signup(other, "frank")
    r = other.get(f"/p/{pid}")
    assert r.status_code == 404 and "Web pitch" not in r.text


def test_new_token_is_shown_once(app):
    c = TestClient(app)
    _signup(c, "gina")
    pid = _project_id(c)
    page = c.get(f"/p/{pid}")
    r = c.post(f"/p/{pid}/tokens", data={"csrf": _csrf(page.text), "name": "Claude connector", "can_write": "true"})
    tok = re.search(r"(rly_a_[\w-]+)", r.text).group(1)
    assert tok not in c.get(f"/p/{pid}").text
    assert c.get(f"/v1/projects/{pid}/state", headers={"Authorization": f"Bearer {tok}"}).status_code == 200


def test_web_download_with_non_ascii_name(app):
    c = TestClient(app)
    _signup(c, "ines")
    pid = _project_id(c)
    page = c.get(f"/p/{pid}")
    c.post(f"/p/{pid}/files", data={"csrf": _csrf(page.text), "expected_version": "0"}, files={"file": ("Model – v2.xlsx", b"data")})
    page = c.get(f"/p/{pid}")
    href = re.search(rf'href="(/p/{pid}/files/[0-9a-f-]+/download)"', page.text).group(1)
    r = c.get(href)
    assert r.status_code == 200 and r.content == b"data"
    assert "filename*=UTF-8''v1_Model%20%E2%80%93%20v2.xlsx" in r.headers["content-disposition"]


def test_open_redirect_is_blocked(app):
    c = TestClient(app)
    page = c.get("/signup")
    r = c.post(
        "/signup",
        data={"csrf": _csrf(page.text), "email": "h@example.com", "password": "a long password", "display_name": "h", "next": "//evil.example.com"},
        follow_redirects=False,
    )
    assert r.headers["location"] == "/"


def test_project_page_uses_plain_words(app):
    """From the solo test with real Claude (2026-12-10): no raw ISO times, no "via api"/"via web",
    and no "r7"-style revision numbers on the project page."""
    c = TestClient(app)
    _signup(c, "dana")
    pid = _project_id(c)
    page = c.get(f"/p/{pid}")
    c.post(f"/p/{pid}/files", data={"csrf": _csrf(page.text), "expected_version": "0"}, files={"file": ("Notes.txt", b"hello")})
    c.post(f"/p/{pid}/log", data={"csrf": _csrf(page.text), "kind": "finding", "text": "A finding", "reason": "why", "accept_now": "true"})
    html = c.get(f"/p/{pid}").text
    assert re.search(r'<time datetime="\d{4}-\d\d-\d\dT[\d:]+Z">[A-Z][a-z]{2} \d{1,2}, \d{4}, \d\d:\d\d UTC</time>', html)
    assert not re.search(r">\s*\d{4}-\d\d-\d\dT", html)  # no bare ISO text
    versions = c.get(f"/p/{pid}?tab=versions").text
    assert "on the web" in versions and "via web" not in versions + html and "via api" not in versions + html
    assert not re.search(r">r\d+<", html) and "Revision " not in html
