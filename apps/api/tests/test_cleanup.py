"""S2: cleanup deletes only dead short-lived rows, respects grace periods exactly, and never
breaks a live login, token, invite, claim or OAuth chain."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from relay_api import admin
from relay_api.maintenance import CODE_GRACE, IDEMPOTENCY_KEEP, INVITE_GRACE, TOKEN_GRACE, CleanupTimer, cleanup
from relay_api.models import (
    Artifact,
    AuthToken,
    EditingClaim,
    Event,
    IdempotencyRecord,
    Invite,
    OAuthClient,
    OAuthCode,
    OAuthPending,
    OAuthRefreshToken,
    Project,
    User,
    utcnow,
)

NOW = utcnow()
SEC = timedelta(seconds=1)


def _count(db, model):
    return db.scalar(select(func.count()).select_from(model))


@pytest.fixture
def world(app, make_user):
    """Alice with a project and a file; returns ids and a db transaction factory."""
    alice = make_user("Alice")
    pid = alice.new_project()
    aid = alice.upload(pid, "m.txt", b"x", 0).json()["artifact_id"]
    with app.state.transaction() as db:
        user = db.scalar(select(User).where(User.email == alice.email))
        db.add(OAuthClient(client_id="c1", info={}))
    return {"alice": alice, "uid": user.id, "pid": pid, "aid": aid, "tx": app.state.transaction}


def _tok(db, uid, pid, *, expires, revoked=None, kind="access"):
    import secrets

    t = AuthToken(
        user_id=uid, token_hash=secrets.token_hex(32), kind=kind, project_id=pid if kind == "access" else None,
        expires_at=expires, revoked_at=revoked,
    )
    db.add(t)
    db.flush()
    return t


def test_grace_boundaries_are_exact(world):
    uid, pid, tx = world["uid"], world["pid"], world["tx"]
    with tx() as db:
        keep_tok = _tok(db, uid, pid, expires=NOW - TOKEN_GRACE)  # exactly at cutoff: kept
        drop_tok = _tok(db, uid, pid, expires=NOW - TOKEN_GRACE - SEC)
        keep_rev = _tok(db, uid, pid, expires=NOW + timedelta(days=9), revoked=NOW - TOKEN_GRACE)
        drop_rev = _tok(db, uid, pid, expires=NOW + timedelta(days=9), revoked=NOW - TOKEN_GRACE - SEC)
        db.add_all([
            OAuthPending(id="p-keep", client_id="c1", params={}, expires_at=NOW),
            OAuthPending(id="p-drop", client_id="c1", params={}, expires_at=NOW - SEC),
            OAuthCode(code_hash="code-keep", client_id="c1", user_id=uid, project_id=pid, params={}, expires_at=NOW - CODE_GRACE),
            OAuthCode(code_hash="code-drop", client_id="c1", user_id=uid, project_id=pid, params={}, expires_at=NOW - CODE_GRACE - SEC),
            OAuthCode(code_hash="code-used", client_id="c1", user_id=uid, project_id=pid, params={}, expires_at=NOW + SEC, used_at=NOW - CODE_GRACE - SEC),
            Invite(project_id=pid, token_hash="i-keep", role="editor", created_by=uid, expires_at=NOW - INVITE_GRACE),
            Invite(project_id=pid, token_hash="i-drop", role="editor", created_by=uid, expires_at=NOW - INVITE_GRACE - SEC),
            Invite(project_id=pid, token_hash="i-used", role="editor", created_by=uid, expires_at=NOW + SEC, used_at=NOW - INVITE_GRACE - SEC, used_by=uid),
            IdempotencyRecord(project_id=pid, actor_id=uid, action="a", key="keep", payload_hash="h", response={}, created_at=NOW - IDEMPOTENCY_KEEP),
            IdempotencyRecord(project_id=pid, actor_id=uid, action="a", key="drop", payload_hash="h", response={}, created_at=NOW - IDEMPOTENCY_KEEP - SEC),
        ])
        ids = {k: v.id for k, v in dict(keep_tok=keep_tok, drop_tok=drop_tok, keep_rev=keep_rev, drop_rev=drop_rev).items()}
    with tx() as db:
        counts = cleanup(db, NOW)
    assert counts["auth_tokens"] == 2
    assert counts["oauth_pending"] == 1
    assert counts["oauth_codes"] == 2
    assert counts["invites"] == 2
    assert counts["idempotency_keys"] == 1
    with tx() as db:
        assert db.get(AuthToken, ids["keep_tok"]) and db.get(AuthToken, ids["keep_rev"])
        assert db.get(AuthToken, ids["drop_tok"]) is None and db.get(AuthToken, ids["drop_rev"]) is None
        assert db.get(OAuthPending, "p-keep") and db.get(OAuthPending, "p-drop") is None
        assert db.get(OAuthCode, "code-keep") and db.get(OAuthCode, "code-drop") is None and db.get(OAuthCode, "code-used") is None
        assert {i.token_hash for i in db.scalars(select(Invite))} == {"i-keep"}


def test_live_rows_untouched_and_second_run_is_empty(world):
    alice, pid, aid, tx = world["alice"], world["pid"], world["aid"], world["tx"]
    assert alice.post(f"/v1/projects/{pid}/files/{aid}/editing", json={}).status_code == 200
    token = alice.access_token(pid)
    alice.invite(pid)
    with tx() as db:
        before = {m.__name__: _count(db, m) for m in (AuthToken, Invite, EditingClaim, Project, Artifact, Event)}
    with tx() as db:
        assert not any(cleanup(db, NOW).values())
    with tx() as db:
        assert {m.__name__: _count(db, m) for m in (AuthToken, Invite, EditingClaim, Project, Artifact, Event)} == before
    r = alice.client.get(f"/v1/projects/{pid}/state", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200


def test_expired_editing_claim_removed_immediately(world):
    tx, pid, aid, uid = world["tx"], world["pid"], world["aid"], world["uid"]
    import uuid

    with tx() as db:
        db.add(EditingClaim(project_id=uuid.UUID(pid), artifact_id=uuid.UUID(aid), user_id=uid, expires_at=NOW - SEC))
    with tx() as db:
        assert cleanup(db, NOW)["editing_claims"] == 1


def test_access_token_kept_while_refresh_token_is_live(world):
    uid, pid, tx = world["uid"], world["pid"], world["tx"]
    long_ago = NOW - TOKEN_GRACE - timedelta(days=1)
    with tx() as db:
        linked = _tok(db, uid, pid, expires=long_ago)  # hourly OAuth token, long expired
        dead_link = _tok(db, uid, pid, expires=long_ago)
        db.add(OAuthRefreshToken(token_hash="r-live", client_id="c1", user_id=uid, project_id=pid,
                                 access_token_id=linked.id, expires_at=NOW + timedelta(days=20)))
        db.add(OAuthRefreshToken(token_hash="r-dead", client_id="c1", user_id=uid, project_id=pid,
                                 access_token_id=dead_link.id, expires_at=long_ago))
        linked_id, dead_id = linked.id, dead_link.id
    with tx() as db:
        counts = cleanup(db, NOW)
    assert counts["oauth_refresh_tokens"] == 1
    with tx() as db:
        assert db.get(AuthToken, linked_id) is not None
        assert db.get(AuthToken, dead_id) is None  # its refresh token was dead too, so both go in one pass
        assert db.get(OAuthRefreshToken, "r-live") is not None


def test_dry_run_counts_without_deleting(world, monkeypatch, capsys):
    uid, pid, tx = world["uid"], world["pid"], world["tx"]
    with tx() as db:
        _tok(db, uid, pid, expires=NOW - TOKEN_GRACE - timedelta(days=1))
    with tx() as db:
        assert cleanup(db, NOW, dry_run=True)["auth_tokens"] == 1
    with tx() as db:
        assert cleanup(db, NOW, dry_run=True)["auth_tokens"] == 1  # still there

    # the CLI uses the configured database; point it at the test database
    import relay_api.admin as adm
    from relay_api.db import make_sessionmaker

    monkeypatch.setattr(adm, "_factory", lambda: (None, make_sessionmaker(_engine(tx))))
    assert admin.main(["cleanup", "--dry-run"]) == 0
    assert '"auth_tokens": 1' in capsys.readouterr().out
    assert admin.main(["cleanup"]) == 0
    with tx() as db:
        assert cleanup(db, NOW, dry_run=True)["auth_tokens"] == 0


def _engine(tx):
    with tx() as db:
        return db.get_bind()


def test_never_deletes_history(world):
    alice, pid, tx = world["alice"], world["pid"], world["tx"]
    with tx() as db:
        before = {m.__name__: _count(db, m) for m in (User, Project, Artifact, Event)}
    with tx() as db:
        cleanup(db, NOW + timedelta(days=3650))  # ten years later: every credential is dead
    with tx() as db:
        assert {m.__name__: _count(db, m) for m in (User, Project, Artifact, Event)} == before
    r = alice.client.post("/v1/auth/login", json={"email": alice.email, "password": "correct horse battery"})
    assert r.status_code == 200  # the account itself still works


def test_timer_zero_starts_nothing_and_failures_are_contained(world):
    t = CleanupTimer(world["tx"], 0)
    t.start()
    assert t.thread is None

    def broken():
        raise RuntimeError("db down")

    bad = CleanupTimer(broken, 5)
    result = bad.run_once()
    assert result["ok"] is False and result["error"] == "RuntimeError"
    good = CleanupTimer(world["tx"], 5)
    assert good.run_once()["ok"] is True


def test_timer_runs_in_background(world):
    import time

    t = CleanupTimer(world["tx"], 1)
    t.interval = 0.05  # don't wait a minute in tests
    t.start()
    try:
        deadline = time.time() + 5
        while t.last_result is None and time.time() < deadline:
            time.sleep(0.02)
        assert t.last_result and t.last_result["ok"]
    finally:
        t.stop()
