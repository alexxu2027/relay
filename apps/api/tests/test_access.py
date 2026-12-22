"""Isolation and authorization tests (spec E01, E08, E09). Written before feature tests."""

import uuid

import pytest


def _project_urls(pid, aid=None, item=None):
    aid = aid or str(uuid.uuid4())
    item = item or str(uuid.uuid4())
    return [
        ("get", f"/v1/projects/{pid}/state", {}),
        ("get", f"/v1/projects/{pid}/context", {}),
        ("get", f"/v1/projects/{pid}/events", {}),
        ("get", f"/v1/projects/{pid}/log", {}),
        ("get", f"/v1/projects/{pid}/tokens", {}),
        ("get", f"/v1/projects/{pid}/files/{aid}/versions", {}),
        ("get", f"/v1/projects/{pid}/files/{aid}/content", {}),
        ("post", f"/v1/projects/{pid}/log", {"json": {"text": "x"}}),
        ("post", f"/v1/projects/{pid}/log/{item}/review", {"json": {"action": "accept", "expected_revision": 1}}),
        ("post", f"/v1/projects/{pid}/invites", {"json": {"role": "editor"}}),
        ("post", f"/v1/projects/{pid}/files/{aid}/editing", {"json": {}}),
        ("post", f"/v1/projects/{pid}/files", {"files": {"file": ("a.txt", b"x")}, "data": {"expected_version": "0"}}),
    ]


def _call(user, method, url, kw):
    return getattr(user, method)(url, **kw)


def test_outsider_gets_same_404_for_real_and_fake_projects(team):
    alice, bob, eve, pid, _ = team
    r = alice.upload(pid, "Model.xlsx", b"v1", 0)
    aid = r.json()["artifact_id"]
    item = alice.post(f"/v1/projects/{pid}/log", json={"text": "note"}).json()["id"]
    for method, url, kw in _project_urls(pid, aid, item):
        real = _call(eve, method, url, kw)
        assert real.status_code == 404, (url, real.status_code, real.text)
        assert real.json()["code"] == "not_found"
    fake_pid = str(uuid.uuid4())
    for method, url, kw in _project_urls(fake_pid):
        fake = _call(eve, method, url, kw)
        assert fake.status_code == 404
    # Same message either way, so existence is not revealed.
    assert eve.get(f"/v1/projects/{pid}/state").json()["message"] == eve.get(f"/v1/projects/{fake_pid}/state").json()["message"]


def test_malformed_ids_are_404_not_500(team):
    _, _, eve, _, _ = team
    for bad in ["not-a-uuid", "1", "'; drop table users; --"]:
        assert eve.get(f"/v1/projects/{bad}/state").status_code == 404


def test_project_list_only_shows_own_projects(team):
    alice, bob, eve, pid, eve_pid = team
    assert {p["project_id"] for p in eve.get("/v1/projects").json()["projects"]} == {eve_pid}
    assert {p["project_id"] for p in bob.get("/v1/projects").json()["projects"]} == {pid}


def test_unauthenticated_requests_are_401(client, team):
    _, _, _, pid, _ = team
    assert client.get(f"/v1/projects/{pid}/state").status_code == 401
    r = client.get(f"/v1/projects/{pid}/state", headers={"Authorization": "Bearer rly_s_forged"})
    assert r.status_code == 401
    assert r.json()["code"] == "unauthorized"


def test_viewer_can_read_but_not_write(team, make_user):
    alice, _, _, pid, _ = team
    vic = make_user("Vic")
    vic.join(alice.invite(pid, "viewer"))
    assert vic.get(f"/v1/projects/{pid}/state").status_code == 200
    assert vic.post(f"/v1/projects/{pid}/log", json={"text": "x"}).status_code == 403
    assert vic.upload(pid, "a.txt", b"x", 0).status_code == 403


def test_only_owner_invites(team):
    _, bob, _, pid, _ = team
    assert bob.post(f"/v1/projects/{pid}/invites", json={"role": "editor"}).status_code == 403


def test_invites_are_single_use(team, make_user):
    alice, _, _, pid, _ = team
    tok = alice.invite(pid)
    make_user("Carol").join(tok)
    r = make_user("Dan").post(f"/v1/invites/{tok}/accept")
    assert r.status_code == 404


def test_expired_invite_is_rejected(team, make_user, engine):
    from sqlalchemy import text

    alice, _, _, pid, _ = team
    tok = alice.invite(pid)
    with engine.begin() as c:
        c.execute(text("update invites set expires_at = now() - interval '1 minute'"))
    assert make_user("Late").post(f"/v1/invites/{tok}/accept").status_code == 404


def test_invite_cannot_be_owner(team):
    alice, _, _, pid, _ = team
    assert alice.post(f"/v1/projects/{pid}/invites", json={"role": "owner"}).status_code == 422


# ---------------------------------------------------------------- access tokens


def test_access_token_is_scoped_to_its_project(team, client):
    alice, _, _, pid, _ = team
    other = alice.new_project("Alice's other project")
    tok = alice.access_token(pid)
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get(f"/v1/projects/{pid}/state", headers=h).status_code == 200
    assert client.get(f"/v1/projects/{other}/state", headers=h).status_code == 404
    assert {p["project_id"] for p in client.get("/v1/projects", headers=h).json()["projects"]} == {pid}


def test_read_only_token_cannot_write(team, client):
    alice, _, _, pid, _ = team
    h = {"Authorization": f"Bearer {alice.access_token(pid, can_write=False)}"}
    assert client.post(f"/v1/projects/{pid}/log", json={"text": "x"}, headers=h).status_code == 403


def test_token_cannot_review_create_projects_or_mint_tokens(team, client):
    alice, _, _, pid, _ = team
    h = {"Authorization": f"Bearer {alice.access_token(pid, can_write=True)}"}
    item = client.post(f"/v1/projects/{pid}/log", json={"text": "AI note"}, headers=h).json()
    assert item["status"] == "draft"
    r = client.post(f"/v1/projects/{pid}/log/{item['id']}/review", json={"action": "accept", "expected_revision": 1}, headers=h)
    assert r.status_code == 403
    assert client.post("/v1/projects", json={"name": "x"}, headers=h).status_code == 403
    assert client.post("/v1/tokens", json={"project_id": pid}, headers=h).status_code == 403
    r = client.post(f"/v1/projects/{pid}/log", json={"text": "x", "accept_now": True}, headers=h)
    assert r.status_code == 403


def test_revoked_token_is_denied_on_next_request(team, client):
    """E09"""
    alice, _, _, pid, _ = team
    r = alice.post("/v1/tokens", json={"project_id": pid})
    tok, tok_id = r.json()["token"], r.json()["id"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get(f"/v1/projects/{pid}/state", headers=h).status_code == 200
    assert alice.post(f"/v1/tokens/{tok_id}/revoke").status_code == 204
    assert client.get(f"/v1/projects/{pid}/state", headers=h).status_code == 401


def test_cannot_revoke_someone_elses_token(team):
    alice, bob, _, pid, _ = team
    tok_id = alice.post("/v1/tokens", json={"project_id": pid}).json()["id"]
    assert bob.post(f"/v1/tokens/{tok_id}/revoke").status_code == 404


def test_viewer_cannot_mint_write_token(team, make_user):
    alice, _, _, pid, _ = team
    vic = make_user("Vic")
    vic.join(alice.invite(pid, "viewer"))
    assert vic.post("/v1/tokens", json={"project_id": pid, "can_write": True}).status_code == 403


def test_removed_project_member_tokens_stop_working(team, client, engine):
    from sqlalchemy import text

    alice, bob, _, pid, _ = team
    h = {"Authorization": f"Bearer {bob.access_token(pid)}"}
    with engine.begin() as c:
        c.execute(text("delete from project_members where role = 'editor'"))
    assert client.get(f"/v1/projects/{pid}/state", headers=h).status_code == 404


# ---------------------------------------------------------------- content isolation (E08)


def test_foreign_content_never_appears_in_context_events_or_search(team):
    alice, _, eve, pid, eve_pid = team
    eve.post(f"/v1/projects/{eve_pid}/log", json={"text": "EVE-SECRET base EBITDA $420m", "accept_now": True})
    eve.upload(eve_pid, "EveModel.xlsx", b"eve-bytes", 0)
    ctx = alice.get(f"/v1/projects/{pid}/context", params={"include_drafts": True}).json()
    blob = str(ctx) + str(alice.get(f"/v1/projects/{pid}/events").json()) + str(alice.get(f"/v1/projects/{pid}/log").json())
    assert "EVE-SECRET" not in blob and "EveModel" not in blob


def test_passwords_and_tokens_are_not_stored_in_plain_text(team, engine):
    from sqlalchemy import text

    alice, *_ = team
    with engine.connect() as c:
        hashes = [r[0] for r in c.execute(text("select password_hash from users"))]
        token_hashes = [r[0] for r in c.execute(text("select token_hash from auth_tokens"))]
    assert all(h.startswith("scrypt$") and "correct horse" not in h for h in hashes)
    assert alice.token not in token_hashes


@pytest.mark.parametrize("email,pw", [("bad-email", "long enough pw"), ("ok@example.com", "short")])
def test_signup_validation(client, email, pw):
    r = client.post("/v1/auth/signup", json={"email": email, "password": pw, "display_name": "X"})
    assert r.status_code == 422


def test_login_error_does_not_reveal_whether_email_exists(client, make_user):
    u = make_user("Real")
    a = client.post("/v1/auth/login", json={"email": u.email, "password": "wrong password!"}).json()["message"]
    b = client.post("/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong password!"}).json()["message"]
    assert a == b


def test_real_passwords_are_slow_to_guess():
    from conftest import REAL_PASSWORD_COST

    assert REAL_PASSWORD_COST >= 2**14
