"""S7: regression tests for problems found in the security review of S1 to S6."""

import threading
import time
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from relay_api import services as svc
from relay_api.errors import NotFound
from relay_api.maintenance import INVITE_GRACE, cleanup
from relay_api.models import WorkspaceInvite, utcnow


def me(u):
    return u.get("/v1/me").json()["user_id"]


@pytest.fixture
def org(make_user):
    olivia, adam, mia = make_user("Olivia"), make_user("Adam"), make_user("Mia")
    wid = olivia.post("/v1/workspaces", json={"name": "Acme"}).json()["workspace_id"]
    for u, role in ((adam, "admin"), (mia, "member")):
        t = olivia.post(f"/v1/workspaces/{wid}/invites", json={"role": role}).json()["token"]
        assert u.post(f"/v1/workspace-invites/{t}/accept").status_code == 200
    pid = olivia.post("/v1/projects", json={"name": "Deal", "workspace_id": wid}).json()["project_id"]
    assert olivia.post(f"/v1/projects/{pid}/members", json={"user_id": me(mia), "role": "editor"}).status_code == 201
    return dict(olivia=olivia, adam=adam, mia=mia, wid=wid, pid=pid)


def _race(app, change, writer_token, pid):
    """Run `change` in one transaction and hold it open; meanwhile a write-access check for
    `writer_token` starts in another. The check must wait, then see the change."""
    factory = app.state.session_factory
    holder = factory()
    result = {}
    started = threading.Event()
    try:
        change(holder)
        holder.flush()

        def writer():
            db = factory()
            try:
                actor = svc.authenticate(db, writer_token, "api")
                started.set()
                svc._membership(db, actor, pid, "write", lock=True)
                result["outcome"] = "allowed"
            except NotFound:
                result["outcome"] = "refused"
            except Exception as exc:  # e.g. a deadlock would land here
                result["outcome"] = f"error: {type(exc).__name__}"
            finally:
                db.rollback()
                db.close()

        t = threading.Thread(target=writer)
        t.start()
        started.wait(5)
        time.sleep(0.3)
        assert t.is_alive(), "the write check did not wait for the change to finish"
        holder.commit()
        t.join(10)
    finally:
        holder.close()
    return result.get("outcome")


def _actor_for(app, u):
    db = app.state.session_factory()
    try:
        return svc.authenticate(db, u.token, "web")
    finally:
        db.close()


def test_write_waits_for_workspace_removal_then_is_refused(app, org):
    olivia, mia, wid, pid = org["olivia"], org["mia"], org["wid"], org["pid"]
    boss, mia_id = _actor_for(app, olivia), me(mia)

    def change(db):
        svc.remove_workspace_member(db, svc.authenticate(db, olivia.token, "web"), wid, mia_id)

    assert _race(app, change, mia.token, pid) == "refused"
    assert boss


def test_write_waits_for_admin_demotion_then_is_refused(app, org):
    olivia, adam, wid, pid = org["olivia"], org["adam"], org["wid"], org["pid"]
    adam_id = me(adam)

    def change(db):
        svc.change_workspace_role(db, svc.authenticate(db, olivia.token, "web"), wid, adam_id, "member")

    assert _race(app, change, adam.token, pid) == "refused"


def test_write_waits_for_project_removal_then_is_refused(app, org):
    olivia, mia, pid = org["olivia"], org["mia"], org["pid"]
    mia_id = me(mia)

    def change(db):
        svc.remove_project_member(db, svc.authenticate(db, olivia.token, "web"), pid, mia_id)

    assert _race(app, change, mia.token, pid) == "refused"


def test_unrelated_change_does_not_block_reads(app, org):
    """Plain reads take no locks, so a slow admin change never stalls people reading."""
    olivia, mia, wid, pid = org["olivia"], org["mia"], org["wid"], org["pid"]
    holder = app.state.session_factory()
    try:
        svc.rename_workspace(holder, svc.authenticate(holder, olivia.token, "web"), wid, "Renamed")
        holder.flush()
        t0 = time.time()
        assert mia.get(f"/v1/projects/{pid}/state").status_code == 200
        assert time.time() - t0 < 2
    finally:
        holder.rollback()
        holder.close()


def test_concurrent_uploads_and_removal_never_deadlock(org, server):
    import httpx

    olivia, mia, adam, wid, pid = org["olivia"], org["mia"], org["adam"], org["wid"], org["pid"]
    codes = []

    def upload(u, i):
        r = httpx.post(f"{server}/v1/projects/{pid}/files", headers=u.h,
                       files={"file": (f"{u.name}{i}.txt", f"{u.name}{i}".encode())}, data={"expected_version": "0"}, timeout=30)
        codes.append(r.status_code)

    ts = [threading.Thread(target=upload, args=(u, i)) for i in range(4) for u in (olivia, mia, adam)]
    ts.append(threading.Thread(target=lambda: codes.append(
        httpx.post(f"{server}/v1/workspaces/{wid}/members/{me(mia)}/remove", headers=olivia.h, timeout=30).status_code)))
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert 500 not in codes and all(c in (200, 201, 404) for c in codes), codes


def test_guest_owner_cannot_probe_workspace_membership(make_user, org):
    olivia, mia, pid = org["olivia"], org["mia"], org["pid"]
    gus = make_user("Gus")
    gus.join(olivia.invite(pid, "editor"))
    olivia.post(f"/v1/projects/{pid}/members/{me(gus)}/role", json={"role": "owner"})
    r_member = gus.post(f"/v1/projects/{pid}/members", json={"user_id": me(mia), "role": "viewer"})
    r_stranger = gus.post(f"/v1/projects/{pid}/members", json={"user_id": str(uuid.uuid4()), "role": "viewer"})
    assert r_member.status_code == r_stranger.status_code == 404
    assert r_member.json()["message"] == r_stranger.json()["message"]


def test_cleanup_covers_workspace_invites(app, org):
    olivia, wid = org["olivia"], org["wid"]
    olivia.post(f"/v1/workspaces/{wid}/invites", json={"role": "member"})  # live: must stay
    now = utcnow()
    with app.state.transaction() as db:
        inv = db.scalars(select(WorkspaceInvite)).all()
        before = len(inv)
        old = WorkspaceInvite(workspace_id=uuid.UUID(wid), token_hash="dead" * 16, role="member",
                              created_by=inv[0].created_by, expires_at=now - INVITE_GRACE - timedelta(seconds=1))
        db.add(old)
    with app.state.transaction() as db:
        assert cleanup(db, now)["workspace_invites"] == 1
    with app.state.transaction() as db:
        assert len(db.scalars(select(WorkspaceInvite)).all()) == before
