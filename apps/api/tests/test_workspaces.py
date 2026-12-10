"""S6: workspaces. Access rules, removal cascades, last-owner protection, invites, outsider
404s, concurrency, web pages and the data migration."""

import threading
import uuid

import pytest
from sqlalchemy import select, text

from relay_api.models import AuthToken, OAuthClient, OAuthRefreshToken, utcnow

PW = "correct horse battery"


def me(u):
    return u.get("/v1/me").json()["user_id"]


def personal(u):
    return [w for w in u.get("/v1/workspaces").json()["workspaces"] if w["personal"]][0]["workspace_id"]


def new_ws(u, name="Acme Capital"):
    r = u.post("/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["workspace_id"]


def ws_invite(u, wid, role="member"):
    r = u.post(f"/v1/workspaces/{wid}/invites", json={"role": role})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def ws_join(u, token):
    r = u.post(f"/v1/workspace-invites/{token}/accept")
    assert r.status_code == 200, r.text
    return r.json()


def project_in(u, wid, name="Deal"):
    r = u.post("/v1/projects", json={"name": name, "workspace_id": wid})
    assert r.status_code == 201, r.text
    return r.json()["project_id"]


@pytest.fixture
def org(make_user):
    """Olivia owns 'Acme'. Adam is an admin, Mia a member, Gus a guest outsider, Xena unrelated.
    Olivia makes project P in Acme; Mia is an editor on it."""
    olivia, adam, mia, gus, xena = (make_user(n) for n in ("Olivia", "Adam", "Mia", "Gus", "Xena"))
    wid = new_ws(olivia)
    ws_join(adam, ws_invite(olivia, wid, "admin"))
    ws_join(mia, ws_invite(olivia, wid, "member"))
    pid = project_in(olivia, wid)
    assert olivia.post(f"/v1/projects/{pid}/members", json={"user_id": me(mia), "role": "editor"}).status_code == 201
    return dict(olivia=olivia, adam=adam, mia=mia, gus=gus, xena=xena, wid=wid, pid=pid)


# ------------------------------------------------------------ basics


def test_signup_creates_personal_workspace_and_projects_go_there(make_user):
    a = make_user("Alice")
    ws = a.get("/v1/workspaces").json()["workspaces"]
    assert len(ws) == 1 and ws[0]["personal"] and ws[0]["role"] == "owner" and ws[0]["name"] == "Alice's workspace"
    pid = a.new_project()
    p = a.get("/v1/projects").json()["projects"][0]
    assert p["project_id"] == pid and p["workspace_id"] == ws[0]["workspace_id"] and p["workspace"] == "Alice's workspace"


def test_admin_opens_every_project_without_a_project_row(org):
    adam, pid = org["adam"], org["pid"]
    st = adam.get(f"/v1/projects/{pid}/state").json()
    assert st["your_role"] == "owner"
    assert me(adam) not in {m["user_id"] for m in st["members"]}
    assert adam.upload(pid, "m.txt", b"by admin", 0).status_code == 201
    item = adam.post(f"/v1/projects/{pid}/log", json={"text": "draft"}).json()
    r = adam.post(f"/v1/projects/{pid}/log/{item['id']}/review", json={"action": "accept", "expected_revision": item["item_revision"]})
    assert r.status_code == 200
    tok = adam.access_token(pid, can_write=True)
    assert adam.client.get(f"/v1/projects/{pid}/state", headers={"Authorization": f"Bearer {tok}"}).status_code == 200
    assert pid in {p["project_id"] for p in adam.get("/v1/projects").json()["projects"]}


def test_plain_member_sees_names_only(org):
    olivia, mia, wid = org["olivia"], org["mia"], org["wid"]
    secret_pid = project_in(olivia, wid, "Secret deal")
    ws = mia.get(f"/v1/workspaces/{wid}").json()
    row = [p for p in ws["projects"] if p["project_id"] == secret_pid][0]
    assert row["name"] == "Secret deal" and row["your_role"] is None
    for path in ("state", "context", "log", "events"):
        assert mia.get(f"/v1/projects/{secret_pid}/{path}").status_code == 404
    assert secret_pid not in {p["project_id"] for p in mia.get("/v1/projects").json()["projects"]}


def test_member_may_create_projects_in_workspace_outsider_may_not(org):
    mia, xena, wid = org["mia"], org["xena"], org["wid"]
    pid = project_in(mia, wid, "Mia's idea")
    assert mia.get(f"/v1/projects/{pid}/state").json()["your_role"] == "owner"
    r = xena.post("/v1/projects", json={"name": "sneaky", "workspace_id": wid})
    assert r.status_code == 404 and r.json()["message"] == "Workspace not found."


def test_outsiders_get_identical_404s(org):
    xena, wid = org["xena"], org["wid"]
    fake = str(uuid.uuid4())
    for w in (wid, fake, "not-a-uuid"):
        r1 = xena.get(f"/v1/workspaces/{w}")
        r2 = xena.post(f"/v1/workspaces/{w}/invites", json={"role": "member"})
        r3 = xena.post(f"/v1/workspaces/{w}/members/{me(xena)}/remove")
        r4 = xena.post(f"/v1/workspaces/{w}/rename", json={"name": "x"})
        for r in (r1, r2, r3, r4):
            assert r.status_code == 404 and r.json()["message"] == "Workspace not found."


def test_tokens_cannot_manage_workspaces(org):
    olivia, pid, wid = org["olivia"], org["pid"], org["wid"]
    tok = olivia.access_token(pid, can_write=True)
    h = {"Authorization": f"Bearer {tok}"}
    assert olivia.client.get("/v1/workspaces", headers=h).status_code == 403
    assert olivia.client.post(f"/v1/workspaces/{wid}/invites", headers=h, json={"role": "admin"}).status_code == 403
    # an admin-level person's token still sees only its one project
    other = project_in(olivia, wid, "Other")
    assert olivia.client.get(f"/v1/projects/{other}/state", headers=h).status_code == 404
    assert [p["project_id"] for p in olivia.client.get("/v1/projects", headers=h).json()["projects"]] == [pid]


# ------------------------------------------------------------ roles and the last owner


def test_last_owner_protected_two_owners_can_each_step_down_once(org):
    olivia, adam, wid = org["olivia"], org["adam"], org["wid"]
    oid, aid = me(olivia), me(adam)
    assert olivia.post(f"/v1/workspaces/{wid}/members/{oid}/role", json={"role": "admin"}).status_code == 409
    assert olivia.post(f"/v1/workspaces/{wid}/members/{oid}/remove").status_code == 409
    assert olivia.post(f"/v1/workspaces/{wid}/members/{aid}/role", json={"role": "owner"}).status_code == 200
    assert olivia.post(f"/v1/workspaces/{wid}/members/{oid}/role", json={"role": "member"}).status_code == 200
    assert adam.post(f"/v1/workspaces/{wid}/members/{aid}/remove").status_code == 409  # now Adam is the last owner


def test_admin_limits(org):
    adam, mia, olivia, wid = org["adam"], org["mia"], org["olivia"], org["wid"]
    assert adam.post(f"/v1/workspaces/{wid}/members/{me(olivia)}/remove").status_code == 403
    assert adam.post(f"/v1/workspaces/{wid}/members/{me(olivia)}/role", json={"role": "member"}).status_code == 403
    assert adam.post(f"/v1/workspaces/{wid}/members/{me(mia)}/role", json={"role": "owner"}).status_code == 403
    assert adam.post(f"/v1/workspaces/{wid}/members/{me(adam)}/role", json={"role": "owner"}).status_code == 403
    assert adam.post(f"/v1/workspaces/{wid}/invites", json={"role": "admin"}).status_code == 403
    assert adam.post(f"/v1/workspaces/{wid}/invites", json={"role": "member"}).status_code == 201
    assert mia.post(f"/v1/workspaces/{wid}/invites", json={"role": "member"}).status_code == 403
    assert mia.post(f"/v1/workspaces/{wid}/rename", json={"name": "Mine"}).status_code == 403
    assert adam.post(f"/v1/workspaces/{wid}/rename", json={"name": "Acme 2"}).json()["name"] == "Acme 2"
    assert adam.post(f"/v1/workspaces/{wid}/members/{me(mia)}/remove").status_code == 200


def test_bad_inputs(org):
    olivia, wid, pid = org["olivia"], org["wid"], org["pid"]
    assert olivia.post(f"/v1/workspaces/{wid}/invites", json={"role": "owner"}).status_code == 422
    assert olivia.post(f"/v1/workspaces/{wid}/members/{me(org['mia'])}/role", json={"role": "god"}).status_code == 422
    assert olivia.post(f"/v1/workspaces/{wid}/members/{uuid.uuid4()}/role", json={"role": "member"}).status_code == 404
    assert olivia.post(f"/v1/workspaces/{wid}/members/nonsense/remove").status_code == 404
    assert olivia.post("/v1/workspaces", json={"name": "  "}).status_code == 422
    assert olivia.post("/v1/workspaces", json={"name": "x" * 201}).status_code == 422
    assert olivia.post(f"/v1/projects/{pid}/members", json={"user_id": me(org["xena"]), "role": "editor"}).status_code == 404
    assert olivia.post(f"/v1/projects/{pid}/members", json={"user_id": "junk", "role": "editor"}).status_code == 404
    assert olivia.post(f"/v1/projects/{pid}/members", json={"user_id": me(org["adam"]), "role": "boss"}).status_code == 422


# ------------------------------------------------------------ removal cascades


def _oauth_grant(app, user_email, pid):
    from relay_api.models import User

    with app.state.transaction() as db:
        uid = db.scalar(select(User.id).where(User.email == user_email))
        if db.get(OAuthClient, "claude") is None:
            db.add(OAuthClient(client_id="claude", info={}))
            db.flush()
        h = uuid.uuid4().hex * 2
        db.add(OAuthRefreshToken(token_hash=h, client_id="claude", user_id=uid, project_id=pid, can_write=True,
                                 expires_at=utcnow().replace(year=utcnow().year + 1)))
        return h


def test_workspace_removal_cuts_everything_in_that_workspace_only(app, org):
    olivia, mia, wid, pid = org["olivia"], org["mia"], org["wid"], org["pid"]
    # Mia also has her own project elsewhere and is a guest on Xena's
    mine = mia.new_project("Mia's own")
    xp = org["xena"].new_project("Xena's")
    mia.join(org["xena"].invite(xp))
    tok_p = mia.access_token(pid, can_write=True)
    tok_mine = mia.access_token(mine, can_write=True)
    grant = _oauth_grant(app, mia.email, pid)
    other_grant = _oauth_grant(app, mia.email, mine)
    mia.post(f"/v1/projects/{pid}/files/" + mia.upload(pid, "f.txt", b"x", 0).json()["artifact_id"] + "/editing", json={})

    r = olivia.post(f"/v1/workspaces/{wid}/members/{me(mia)}/remove")
    assert r.status_code == 200 and r.json()["removed_from_projects"] == 1

    assert mia.get(f"/v1/projects/{pid}/state").status_code == 404  # session: immediately
    assert mia.client.get(f"/v1/projects/{pid}/state", headers={"Authorization": f"Bearer {tok_p}"}).status_code == 401
    assert mia.get(f"/v1/workspaces/{wid}").status_code == 404
    with app.state.transaction() as db:
        assert db.get(OAuthRefreshToken, grant).revoked_at is not None
        assert db.get(OAuthRefreshToken, other_grant).revoked_at is None
    st = olivia.get(f"/v1/projects/{pid}/state").json()
    assert me(mia) not in {m["user_id"] for m in st["members"]}
    from relay_api.models import EditingClaim

    with app.state.transaction() as db:  # her "I'm editing" marker in that project is gone
        assert db.scalar(select(EditingClaim).where(EditingClaim.project_id == uuid.UUID(pid))) is None
    # untouched elsewhere
    assert mia.get(f"/v1/projects/{mine}/state").status_code == 200
    assert mia.client.get(f"/v1/projects/{mine}/state", headers={"Authorization": f"Bearer {tok_mine}"}).status_code == 200
    assert mia.get(f"/v1/projects/{xp}/state").status_code == 200


def test_demoting_admin_revokes_tokens_for_projects_they_lose(app, org):
    olivia, adam, wid, pid = org["olivia"], org["adam"], org["wid"], org["pid"]
    other = project_in(olivia, wid, "Other")
    assert olivia.post(f"/v1/projects/{other}/members", json={"user_id": me(adam), "role": "viewer"}).status_code == 201
    t_p, t_other = adam.access_token(pid, True), adam.access_token(other, False)
    assert olivia.post(f"/v1/workspaces/{wid}/members/{me(adam)}/role", json={"role": "member"}).status_code == 200
    H = lambda t: {"Authorization": f"Bearer {t}"}  # noqa: E731
    assert adam.client.get(f"/v1/projects/{pid}/state", headers=H(t_p)).status_code == 401  # lost P: revoked
    r = adam.client.get(f"/v1/projects/{other}/state", headers=H(t_other))
    assert r.status_code == 200 and r.json()["your_role"] == "viewer"  # kept Other as a viewer


def test_project_member_remove_and_roles(app, org):
    olivia, mia, adam, pid = org["olivia"], org["mia"], org["adam"], org["pid"]
    oid, mid = me(olivia), me(mia)
    assert olivia.post(f"/v1/projects/{pid}/members/{oid}/role", json={"role": "editor"}).status_code == 409  # last project owner
    assert olivia.post(f"/v1/projects/{pid}/members/{oid}/remove").status_code == 409
    assert mia.post(f"/v1/projects/{pid}/members/{oid}/remove").status_code == 403  # editors can't remove others
    tok = mia.access_token(pid, can_write=True)
    assert olivia.post(f"/v1/projects/{pid}/members/{mid}/role", json={"role": "viewer"}).status_code == 200
    assert mia.upload(pid, "x.txt", b"x", 0).status_code == 403  # viewer now
    assert mia.client.post(f"/v1/projects/{pid}/log", json={"text": "t"}, headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    r = mia.post(f"/v1/projects/{pid}/members/{mid}/remove")  # leaving
    assert r.status_code == 200 and r.json()["still_has_access_via_workspace"] is False
    assert mia.client.get(f"/v1/projects/{pid}/state", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    # removing a workspace admin's project row doesn't lock them out, and their tokens stay
    assert olivia.post(f"/v1/projects/{pid}/members", json={"user_id": me(adam), "role": "viewer"}).status_code == 201
    atok = adam.access_token(pid, True)
    r = olivia.post(f"/v1/projects/{pid}/members/{me(adam)}/remove")
    assert r.json()["still_has_access_via_workspace"] is True
    assert adam.client.get(f"/v1/projects/{pid}/state", headers={"Authorization": f"Bearer {atok}"}).status_code == 200
    events = [e["type"] for e in olivia.get(f"/v1/projects/{pid}/events").json()["events"]]
    assert "member.removed" in events and "member.role_changed" in events


def test_guest_via_project_invite_still_works(org):
    olivia, gus, pid, wid = org["olivia"], org["gus"], org["pid"], org["wid"]
    gus.join(olivia.invite(pid, "viewer"))
    assert gus.get(f"/v1/projects/{pid}/state").json()["your_role"] == "viewer"
    assert gus.get(f"/v1/workspaces/{wid}").status_code == 404  # a guest isn't in the workspace


# ------------------------------------------------------------ invites


def test_workspace_invite_single_use_expiry_and_no_downgrade(app, org):
    olivia, adam, xena, wid = org["olivia"], org["adam"], org["xena"], org["wid"]
    t = ws_invite(olivia, wid, "member")
    assert ws_join(adam, t)["role"] == "admin"  # an admin accepting a member invite stays admin
    assert xena.post(f"/v1/workspace-invites/{t}/accept").status_code == 404  # used
    t2 = ws_invite(olivia, wid, "member")
    with app.state.transaction() as db:
        db.execute(text("update workspace_invites set expires_at = now() - interval '1 second' where used_at is null"))
    assert xena.post(f"/v1/workspace-invites/{t2}/accept").status_code == 404
    assert xena.post("/v1/workspace-invites/rly_w_madeup/accept").status_code == 404
    tok = olivia.access_token(org["pid"])
    t3 = ws_invite(olivia, wid)
    assert xena.client.post(f"/v1/workspace-invites/{t3}/accept", headers={"Authorization": f"Bearer {tok}"}).status_code == 403


def test_invite_race_only_one_wins(org, server):
    import httpx

    olivia, wid = org["olivia"], org["wid"]
    t = ws_invite(olivia, wid)
    people = [org["xena"], org["gus"]]
    codes = []

    def go(u):
        codes.append(httpx.post(f"{server}/v1/workspace-invites/{t}/accept", headers=u.h, timeout=30).status_code)

    ts = [threading.Thread(target=go, args=(u,)) for u in people]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert sorted(codes) == [200, 404]


def test_last_owner_race(org, server):
    """Two owners each try to step down at the same time: exactly one succeeds."""
    import httpx

    olivia, adam, wid = org["olivia"], org["adam"], org["wid"]
    olivia.post(f"/v1/workspaces/{wid}/members/{me(adam)}/role", json={"role": "owner"})
    codes = []

    def go(u):
        codes.append(httpx.post(f"{server}/v1/workspaces/{wid}/members/{me(u)}/role", headers=u.h, json={"role": "member"}, timeout=30).status_code)

    ts = [threading.Thread(target=go, args=(u,)) for u in (olivia, adam)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert sorted(codes) == [200, 409]


def test_project_last_owner_race(org, server):
    import httpx

    olivia, pid, mia = org["olivia"], org["pid"], org["mia"]
    olivia.post(f"/v1/projects/{pid}/members/{me(mia)}/role", json={"role": "owner"})
    codes = []

    def go(u):
        codes.append(httpx.post(f"{server}/v1/projects/{pid}/members/{me(u)}/remove", headers=u.h, timeout=30).status_code)

    ts = [threading.Thread(target=go, args=(u,)) for u in (olivia, mia)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    assert sorted(codes) == [200, 409]


def test_project_cap_counts_across_workspaces(app, org):
    from dataclasses import replace

    app.state.settings = replace(app.state.settings, max_projects_per_user=3)
    mia, wid = org["mia"], org["wid"]
    mia.new_project("personal 1")
    project_in(mia, wid, "acme 1")
    project_in(mia, wid, "acme 2")
    assert mia.post("/v1/projects", json={"name": "four", "workspace_id": wid}).status_code == 413
    assert mia.post("/v1/projects", json={"name": "four"}).status_code == 413


# ------------------------------------------------------------ connector and web


def test_connector_lists_workspace(org, server):
    import asyncio

    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    olivia, pid = org["olivia"], org["pid"]
    tok = olivia.access_token(pid)

    async def go():
        async with streamablehttp_client(f"{server}/mcp", headers={"Authorization": f"Bearer {tok}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = await s.call_tool("list_projects", {})
                return res.structuredContent or res.content[0].text

    out = asyncio.run(go())
    text_out = str(out)
    assert "Acme Capital" in text_out and pid in text_out


def _web(u):
    c = u.client
    c.cookies.set("relay_session", u.token)
    c.get("/")
    return c, c.cookies.get("relay_csrf")


def test_web_workspace_flow(org):
    olivia, mia, wid, pid = org["olivia"], org["mia"], org["wid"], org["pid"]
    c, csrf = _web(olivia)
    home = c.get("/").text
    assert "Acme Capital" in home and f"/w/{wid}" in home
    page = c.get(f"/w/{wid}").text
    assert "Mia" in page and "Adam" in page and "Deal" in page
    r = c.post(f"/w/{wid}/invite", data={"role": "admin", "csrf": csrf})
    assert "/workspace-invite/rly_w_" in r.text
    r = c.post(f"/w/{wid}/rename", data={"name": "<script>alert(1)</script>", "csrf": csrf})
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text
    r = c.post(f"/w/{wid}/rename", data={"name": "Acme", "csrf": "wrong"}, follow_redirects=False)
    assert "err=" in r.headers["location"]
    assert olivia.get(f"/v1/workspaces/{wid}").json()["name"] != "Acme"
    r = c.post("/projects", data={"name": "Web deal", "workspace_id": wid, "csrf": csrf})
    assert "Project created" in r.text
    proj = c.get(f"/p/{pid}?view=setup").text
    assert "<h2>People</h2>" in proj and "Workspace page" in proj
    r = c.post(f"/p/{pid}/members/{me(mia)}/role", data={"role": "viewer", "csrf": csrf})
    assert "Role changed" in r.text
    r = c.post(f"/w/{wid}/members/{me(mia)}/remove", data={"csrf": csrf})
    assert "Member removed" in r.text
    # outsider web view gives the same not-found page
    x, _ = _web(org["xena"])
    assert x.get(f"/w/{wid}").status_code == 404 and x.get(f"/w/{uuid.uuid4()}").status_code == 404


def test_web_workspace_invite_page(org):
    olivia, xena, wid = org["olivia"], org["xena"], org["wid"]
    t = ws_invite(olivia, wid)
    anon = xena.client.__class__(xena.client.app)
    assert "Create an account" in anon.get(f"/workspace-invite/{t}").text
    c, csrf = _web(xena)
    assert "Join Acme Capital" in c.get(f"/workspace-invite/{t}").text
    r = c.post(f"/workspace-invite/{t}", data={"csrf": csrf})
    assert "You joined Acme Capital as member" in r.text
    assert c.get(f"/workspace-invite/{t}").status_code == 404


# ------------------------------------------------------------ migration


def test_migration_moves_existing_projects_into_personal_workspaces(engine):
    from alembic import command
    from alembic.config import Config
    from pathlib import Path

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes["url"] = engine.url.render_as_string(hide_password=False)
    with engine.begin() as conn:
        conn.execute(text("drop schema public cascade; create schema public;"))
    command.upgrade(cfg, "e52a80d948ce")  # the schema before workspaces
    u1, u2, p1, p2 = (uuid.uuid4() for _ in range(4))
    with engine.begin() as conn:
        for uid, name in ((u1, "Alex"), (u2, "Nacho O'Brien")):
            conn.execute(text("insert into users (id, email, display_name, password_hash, created_at) values (:i, :e, :n, 'x', now())"),
                         {"i": uid, "e": f"{uid.hex[:6]}@example.com", "n": name})
        for pid, owner in ((p1, u1), (p2, u2)):
            conn.execute(text("insert into projects (id, name, owner_id, revision, created_at) values (:i, 'P', :o, 0, now())"), {"i": pid, "o": owner})
            conn.execute(text("insert into project_members (project_id, user_id, role, joined_at) values (:p, :u, 'owner', now())"), {"p": pid, "u": owner})
        conn.execute(text("insert into project_members (project_id, user_id, role, joined_at) values (:p, :u, 'editor', now())"), {"p": p1, "u": u2})
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        ws = conn.execute(text("select w.name, w.personal, m.user_id, m.role from workspaces w join workspace_members m on m.workspace_id = w.id order by w.name")).all()
        assert [(n, p, r) for n, p, _, r in ws] == [("Alex's workspace", True, "owner"), ("Nacho O'Brien's workspace", True, "owner")]
        rows = dict(conn.execute(text("select p.id, m.user_id from projects p join workspace_members m on m.workspace_id = p.workspace_id")).all())
        assert rows == {p1: u1, p2: u2}
        # Nacho's editor role on Alex's project is unchanged, and he gets no admin power there
        assert conn.execute(text("select role from project_members where project_id = :p and user_id = :u"), {"p": p1, "u": u2}).scalar() == "editor"
    command.downgrade(cfg, "e52a80d948ce")
    command.upgrade(cfg, "head")  # downgrade works and the schema is back for later tests
    with engine.begin() as conn:
        conn.execute(text("truncate users, projects, project_members, workspaces, workspace_members cascade"))
