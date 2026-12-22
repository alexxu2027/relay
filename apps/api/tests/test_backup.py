"""S4: a backup restores exactly, the app works on the restored data, and every kind of
damaged or mismatched backup is refused before anything is written."""

import json
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, text

from relay_api import admin
from relay_api.backup import BackupError, _encode, _tables, backup, restore, verify
from relay_api.models import OAuthClient, OAuthRefreshToken, User, utcnow
from relay_api.storage import LocalStorage

PW = "correct horse battery"


def snapshot(engine) -> dict:
    out = {}
    with engine.connect() as conn:
        for t in _tables():
            order = list(t.primary_key.columns) or list(t.columns)
            out[t.name] = [{k: _encode(v) for k, v in r.items()} for r in conn.execute(select(t).order_by(*order)).mappings()]
    return out


def wipe_schema(engine):
    with engine.begin() as conn:
        conn.execute(text("drop schema public cascade; create schema public;"))


@pytest.fixture
def populated(app, team):
    """A realistic project: two members, a viewer invite, several versions (one with a
    non-ASCII name), log items with review history, an access token, context receipts,
    idempotency records and OAuth rows."""
    alice, bob, eve, pid, eve_pid = team
    alice.invite(pid, "viewer")
    wid = alice.post("/v1/workspaces", json={"name": "Équipe Sphère"}).json()["workspace_id"]
    t = alice.post(f"/v1/workspaces/{wid}/invites", json={"role": "admin"}).json()["token"]
    bob.post(f"/v1/workspace-invites/{t}/accept")
    alice.post(f"/v1/workspaces/{wid}/invites", json={"role": "member"})  # left unused
    a1 = alice.upload(pid, "Model – vF3 (été).txt", "première version".encode(), 0).json()
    alice.upload(pid, "Model – vF3 (été).txt", b"second version", 1)
    bob.upload(pid, "deck.txt", b"deck v1", 0)
    item = alice.post(f"/v1/projects/{pid}/log", json={"kind": "decision", "text": "Use 19.2x — bull case", "source": {"note": "ünïcode", "n": [1, 2]}},
                      headers={"Idempotency-Key": "k1"}).json()
    alice.post(f"/v1/projects/{pid}/log/{item['id']}/review", json={"action": "accept", "expected_revision": item["item_revision"]})
    tok = alice.access_token(pid, can_write=True)
    alice.client.get(f"/v1/projects/{pid}/context", headers={"Authorization": f"Bearer {tok}"})
    with app.state.transaction() as db:
        uid = db.scalar(select(User.id).where(User.email == alice.email))
        db.add(OAuthClient(client_id="claude", info={"redirect_uris": ["https://claude.ai/cb"], "name": "Claude"}))
        db.flush()
        db.add(OAuthRefreshToken(token_hash="r" * 64, client_id="claude", user_id=uid, project_id=pid, can_write=True,
                                 expires_at=utcnow() + timedelta(days=30)))
    return {"alice": alice, "bob": bob, "pid": pid, "aid": a1["artifact_id"], "token": tok}


def test_full_round_trip(app, engine, populated, tmp_path, make_user):
    before = snapshot(engine)
    m = backup(engine, app.state.storage, tmp_path / "bk")
    assert m["tables"]["artifact_versions"]["rows"] == 3 and len(m["files"]) == 3

    wipe_schema(engine)
    fresh = LocalStorage(tmp_path / "restored-storage")
    restore(engine, fresh, tmp_path / "bk")
    assert snapshot(engine) == before
    assert set(fresh.iter_keys()) == set(m["files"])

    # the app works on the restored data
    app.state.storage = fresh
    from relay_api.analysis import run_after_upload

    app.state.after_upload = run_after_upload(fresh)
    alice, pid, aid = populated["alice"], populated["pid"], populated["aid"]
    r = alice.client.post("/v1/auth/login", json={"email": alice.email, "password": PW})
    assert r.status_code == 200
    alice.token = r.json()["token"]
    r = alice.get(f"/v1/projects/{pid}/files/{aid}/content")
    assert r.content == b"second version"
    r = alice.get(f"/v1/projects/{pid}/files/{aid}/content", params={"version": 1})
    assert r.content == "première version".encode()
    assert alice.upload(pid, "Model – vF3 (été).txt", b"third", 2).json()["version"] == 3
    n = alice.post(f"/v1/projects/{pid}/log", json={"text": "after restore"}).json()["number"]
    assert n == max(i["number"] for i in before["log_items"]) + 1
    # auto-numbered tables carry on from the restored maximum
    alice.client.get(f"/v1/projects/{pid}/context", headers={"Authorization": f"Bearer {populated['token']}"})
    ids = [r["id"] for r in snapshot(engine)["context_receipts"]]
    assert ids == sorted(set(ids)) and ids[-1] == max(r["id"] for r in before["context_receipts"]) + 1
    # the old access token still works; the idempotency key still replays
    r = alice.client.get(f"/v1/projects/{pid}/state", headers={"Authorization": f"Bearer {populated['token']}"})
    assert r.status_code == 200
    r = alice.post(f"/v1/projects/{pid}/log", json={"kind": "decision", "text": "Use 19.2x — bull case", "source": {"note": "ünïcode", "n": [1, 2]}},
                   headers={"Idempotency-Key": "k1"})
    assert r.status_code == 200 and r.json().get("replayed")


def test_restore_refuses_non_empty_database(app, engine, populated, tmp_path):
    backup(engine, app.state.storage, tmp_path / "bk")
    before = snapshot(engine)
    with pytest.raises(BackupError, match="not empty"):
        restore(engine, app.state.storage, tmp_path / "bk")
    assert snapshot(engine) == before


def test_restore_with_wipe_replaces_newer_data(app, engine, populated, tmp_path):
    before = snapshot(engine)
    backup(engine, app.state.storage, tmp_path / "bk")
    populated["alice"].new_project("made after the backup")
    restore(engine, app.state.storage, tmp_path / "bk", wipe=True)
    assert snapshot(engine) == before


def test_restore_into_empty_schema_at_same_revision(app, engine, populated, tmp_path):
    before = snapshot(engine)
    backup(engine, app.state.storage, tmp_path / "bk")
    with engine.begin() as conn:
        conn.execute(text("truncate " + ", ".join(t.name for t in _tables()) + " restart identity cascade"))
    restore(engine, app.state.storage, tmp_path / "bk")
    assert snapshot(engine) == before


def _damage_cases():
    def no_manifest(d):
        (d / "manifest.json").unlink()

    def bad_json(d):
        (d / "manifest.json").write_text("{not json")

    def table_byte(d):
        p = d / "db" / "log_items.jsonl"
        p.write_bytes(p.read_bytes().replace(b"19.2x", b"99.2x"))

    def table_missing(d):
        (d / "db" / "events.jsonl").unlink()

    def file_byte(d):
        f = next((d / "files").iterdir())
        f.write_bytes(f.read_bytes() + b"!")

    def file_missing(d):
        next((d / "files").iterdir()).unlink()

    def file_unlisted(d):
        m = json.loads((d / "manifest.json").read_text())
        m["files"].pop(next(iter(m["files"])))
        (d / "manifest.json").write_text(json.dumps(m))

    def newer_schema(d):
        m = json.loads((d / "manifest.json").read_text())
        m["schema_revision"] = "ffffffffffff"
        (d / "manifest.json").write_text(json.dumps(m))

    def wrong_format(d):
        m = json.loads((d / "manifest.json").read_text())
        m["format"] = "something-else/9"
        (d / "manifest.json").write_text(json.dumps(m))

    def traversal_name(d):
        m = json.loads((d / "manifest.json").read_text())
        m["files"]["../../evil"] = 1
        (d / "manifest.json").write_text(json.dumps(m))

    def extra_table(d):
        m = json.loads((d / "manifest.json").read_text())
        m["tables"]["mystery"] = {"rows": 0, "sha256": "0" * 64}
        (d / "manifest.json").write_text(json.dumps(m))

    return {k: v for k, v in locals().items()}


@pytest.mark.parametrize("case", list(_damage_cases()))
def test_damaged_backup_refused_before_writing(app, engine, populated, tmp_path, case):
    backup(engine, app.state.storage, tmp_path / "bk")
    _damage_cases()[case](tmp_path / "bk")
    wipe_schema(engine)
    target = LocalStorage(tmp_path / "target")
    with pytest.raises(BackupError):
        restore(engine, target, tmp_path / "bk")
    with engine.connect() as conn:  # nothing written: no tables were even created
        assert conn.execute(text("select to_regclass('public.users')")).scalar() is None
    assert list(target.iter_keys()) == []
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.attributes["url"] = engine.url.render_as_string(hide_password=False)
    command.upgrade(cfg, "head")  # leave the schema in place for later tests


def test_backup_refuses_non_empty_folder_and_damaged_source(app, engine, populated, tmp_path):
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "x").write_text("x")
    with pytest.raises(BackupError, match="not empty"):
        backup(engine, app.state.storage, tmp_path / "used")
    # a damaged stored file fails the backup, which then has no manifest
    st = app.state.storage
    key = next(st.iter_keys())
    (st.root / key[:2] / key).write_bytes(b"rot")
    with pytest.raises(Exception):
        backup(engine, st, tmp_path / "bk")
    with pytest.raises(BackupError, match="did not finish"):
        verify(tmp_path / "bk")


def test_snapshot_is_consistent_during_uploads(app, engine, populated, tmp_path, server):
    """Uploads running during a backup never produce a version row without its file."""
    import httpx

    alice, pid = populated["alice"], populated["pid"]
    stop = threading.Event()

    def churn():
        i = 0
        while not stop.is_set():
            httpx.post(f"{server}/v1/projects/{pid}/files", headers=alice.h,
                       files={"file": (f"churn{i}.txt", f"c{i}".encode())}, data={"expected_version": "0"}, timeout=30)
            i += 1

    t = threading.Thread(target=churn)
    t.start()
    try:
        for n in range(3):
            backup(engine, app.state.storage, tmp_path / f"bk{n}")
            verify(tmp_path / f"bk{n}")
    finally:
        stop.set()
        t.join()


def test_local_backup_restores_into_s3(app, engine, populated, tmp_path, s3_endpoint):
    from conftest import new_bucket

    from relay_api.storage import S3Storage

    before = snapshot(engine)
    m = backup(engine, app.state.storage, tmp_path / "bk")
    wipe_schema(engine)
    s3 = S3Storage(new_bucket(s3_endpoint), s3_endpoint, "us-east-1")
    restore(engine, s3, tmp_path / "bk")
    assert snapshot(engine) == before
    assert all(s3.get(k) for k in m["files"])


def test_cli_backup_verify_restore(app, engine, populated, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(admin, "_engine_and_storage", lambda: (engine, app.state.storage))
    monkeypatch.setattr(admin, "load_settings", lambda: type("S", (), {"database_url": engine.url.render_as_string(hide_password=False)})())
    assert admin.main(["backup", "--out", str(tmp_path / "bk")]) == 0
    assert admin.main(["verify-backup", "--from", str(tmp_path / "bk")]) == 0
    assert admin.main(["restore", "--from", str(tmp_path / "bk")]) == 1  # refused: not empty
    assert "nothing was changed" in capsys.readouterr().out
    assert admin.main(["restore", "--from", str(tmp_path / "bk"), "--i-know-this-wipes"]) == 0
    (tmp_path / "bk" / "manifest.json").unlink()
    assert admin.main(["verify-backup", "--from", str(tmp_path / "bk")]) == 1


def test_daily_backup_checks_itself_and_keeps_only_the_newest(app, team, tmp_path, monkeypatch):
    from relay_api import admin

    monkeypatch.setenv("RELAY_DATABASE_URL", app.state.engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("RELAY_STORAGE_DIR", str(app.state.settings.storage_dir))
    root = tmp_path / "b"
    for name in ("relay-20200101-000000", "relay-20200102-000000", "my notes", "relay-20200103-000000"):
        (root / name).mkdir(parents=True)
    for name in ("relay-20200101-000000", "relay-20200102-000000"):
        (root / name / "manifest.json").write_text("{}")
    assert admin.main(["backup-daily", "--dir", str(root), "--keep", "2"]) == 0
    left = {p.name for p in root.iterdir() if p.is_dir()}
    # The oldest finished backup went; other folders and unfinished ones are not touched.
    assert {"relay-20200102-000000", "my notes", "relay-20200103-000000"} < left and "relay-20200101-000000" not in left and len(left) == 4
    assert "OK relay-" in (root / "backup.log").read_text()
    monkeypatch.setattr("relay_api.backup.verify", lambda *a: (_ for _ in ()).throw(RuntimeError()))
    assert admin.main(["backup-daily", "--dir", str(root), "--keep", "1"]) == 1
    assert (root / "relay-20200102-000000").exists() and "FAILED" in (root / "backup.log").read_text()


def test_accounts_command_says_when_there_are_none(app, make_user, monkeypatch):
    from relay_api import admin

    monkeypatch.setenv("RELAY_DATABASE_URL", app.state.engine.url.render_as_string(hide_password=False))
    assert admin.main(["accounts"]) == 1
    make_user("Alice")
    assert admin.main(["accounts"]) == 0
