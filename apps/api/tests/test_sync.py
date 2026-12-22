"""C5: the folder helper. Two simulated people, two folders, one running Relay server."""

import time
from pathlib import Path

import pytest

from relay_artifacts import synthetic
from relay_sync.cli import main as sync_main
from relay_sync.engine import Syncer, conflict_name, lock_file_for

LATER = lambda: time.time() + 60  # noqa: E731  (skip the "still being written" settle delay)


@pytest.fixture
def pair(server, team, tmp_path):
    alice, bob, _, pid, _ = team
    a_dir, b_dir = tmp_path / "alice", tmp_path / "bob"
    a_dir.mkdir()
    b_dir.mkdir()
    a = Syncer(a_dir, server, alice.access_token(pid, can_write=True), pid)
    b = Syncer(b_dir, server, bob.access_token(pid, can_write=True), pid)
    return a, b, a_dir, b_dir, alice, bob, pid


def sync(s: Syncer, me: str):
    return s.sync_once(me, now=LATER())


def test_save_uploads_and_collaborator_receives(pair):
    a, b, a_dir, b_dir, *_ = pair
    (a_dir / "Notes.txt").write_bytes(b"v1 from alice")
    rep = sync(a, "Alice")
    assert rep.uploaded == ["Notes.txt v1"]
    rep = sync(b, "Bob")
    assert rep.downloaded == ["Notes.txt v1 from Alice"]
    assert (b_dir / "Notes.txt").read_bytes() == b"v1 from alice"
    (b_dir / "Notes.txt").write_bytes(b"v2 from bob")
    assert sync(b, "Bob").uploaded == ["Notes.txt v2"]
    assert sync(a, "Alice").downloaded == ["Notes.txt v2 from Bob"]
    assert (a_dir / "Notes.txt").read_bytes() == b"v2 from bob"
    assert sync(a, "Alice").lines() == [] and sync(b, "Bob").lines() == []  # settled


def test_both_edit_keeps_both_and_resolves(pair):
    a, b, a_dir, b_dir, alice, *_ , pid = pair
    (a_dir / "Model.txt").write_bytes(b"base")
    sync(a, "Alice")
    sync(b, "Bob")
    (a_dir / "Model.txt").write_bytes(b"alice edit")
    (b_dir / "Model.txt").write_bytes(b"bob edit")
    assert sync(b, "Bob").uploaded == ["Model.txt v2"]
    rep = sync(a, "Alice")
    assert len(rep.conflicts) == 1 and rep.uploaded == []
    copy = a_dir / conflict_name("Model.txt", 2, "Bob")
    assert copy.read_bytes() == b"bob edit"
    assert (a_dir / "Model.txt").read_bytes() == b"alice edit"  # untouched
    assert "waiting" in " ".join(sync(a, "Alice").lines())  # stays parked until resolved
    # Alice merges and deletes the conflict copy; her file becomes v3.
    (a_dir / "Model.txt").write_bytes(b"merged")
    copy.unlink()
    assert sync(a, "Alice").uploaded == ["Model.txt v3"]
    assert sync(b, "Bob").downloaded == ["Model.txt v3 from Alice"]
    assert (b_dir / "Model.txt").read_bytes() == b"merged"
    # Nothing was ever lost: every version is in Relay.
    files = alice.get(f"/v1/projects/{pid}/state").json()["files"]
    aid = files[0]["artifact_id"]
    contents = [alice.get(f"/v1/projects/{pid}/files/{aid}/content", params={"version": v}).content for v in (1, 2, 3)]
    assert contents == [b"base", b"bob edit", b"merged"]


def test_upload_race_becomes_conflict_not_overwrite(pair):
    a, b, a_dir, b_dir, *_ = pair
    (a_dir / "Deck.txt").write_bytes(b"base")
    sync(a, "Alice")
    sync(b, "Bob")
    (a_dir / "Deck.txt").write_bytes(b"alice")
    stale = a.remote_files()  # Alice's helper reads state...
    (b_dir / "Deck.txt").write_bytes(b"bob")
    sync(b, "Bob")  # ...Bob uploads v2 in between...
    a.remote_files = lambda: stale if not hasattr(a, "_x") and not setattr(a, "_x", 1) else Syncer.remote_files(a)
    rep = sync(a, "Alice")  # ...Alice's upload with expected_version=1 gets 409
    assert rep.uploaded == [] and len(rep.conflicts) == 1
    assert (a_dir / conflict_name("Deck.txt", 2, "Bob")).read_bytes() == b"bob"


def test_file_open_in_office_is_not_replaced(pair):
    a, b, a_dir, b_dir, *_ = pair
    (a_dir / "Model.xlsx").write_bytes(b"one")
    sync(a, "Alice")
    sync(b, "Bob")
    (a_dir / "Model.xlsx").write_bytes(b"two")
    sync(a, "Alice")
    lock = lock_file_for(b_dir, "Model.xlsx")
    lock.write_bytes(b"lock")
    rep = sync(b, "Bob")
    assert rep.downloaded == [] and "close the file" in rep.waiting[0]
    assert (b_dir / "Model.xlsx").read_bytes() == b"one"
    lock.unlink()
    assert sync(b, "Bob").downloaded == ["Model.xlsx v2 from Alice"]


def test_ignored_files_are_not_uploaded(pair):
    a, _, a_dir, *_ = pair
    for n in ["~$Model.xlsx", ".hidden", "scratch.tmp", "Model (conflict v2 from Bob).xlsx"]:
        (a_dir / n).write_bytes(b"x")
    assert sync(a, "Alice").uploaded == []


def test_files_still_being_written_wait(pair):
    a, _, a_dir, *_ = pair
    (a_dir / "Fresh.txt").write_bytes(b"x")
    assert a.sync_once("Alice", now=time.time()).uploaded == []  # just written: settle first
    assert sync(a, "Alice").uploaded == ["Fresh.txt v1"]


def test_editing_warning(pair):
    a, b, a_dir, b_dir, *_ = pair
    (a_dir / "Model.txt").write_bytes(b"one")
    sync(a, "Alice")
    sync(b, "Bob")
    b.set_editing("Model.txt")
    (a_dir / "Model.txt").write_bytes(b"alice too")
    rep = sync(a, "Alice")
    assert any("Bob is editing Model.txt" in w for w in rep.warnings)


def test_deleted_local_file_comes_back(pair):
    a, _, a_dir, *_ = pair
    (a_dir / "Keep.txt").write_bytes(b"keep")
    sync(a, "Alice")
    (a_dir / "Keep.txt").unlink()
    assert sync(a, "Alice").downloaded == ["Keep.txt v1 from Alice"]


def test_first_sync_with_different_existing_file_is_a_conflict(pair):
    a, b, a_dir, b_dir, *_ = pair
    (a_dir / "Plan.txt").write_bytes(b"alice's")
    sync(a, "Alice")
    (b_dir / "Plan.txt").write_bytes(b"bob's own older copy")
    rep = sync(b, "Bob")
    assert len(rep.conflicts) == 1
    assert (b_dir / "Plan.txt").read_bytes() == b"bob's own older copy"


def test_model_upload_reports_change_summary(pair, tmp_path):
    a, b, a_dir, b_dir, *_ = pair
    files = synthetic.build(tmp_path / "syn")
    (a_dir / "Deck.pptx").write_bytes(files.deck.read_bytes())
    (a_dir / "Model.xlsx").write_bytes(files.model_v1.read_bytes())
    sync(a, "Alice")
    sync(b, "Bob")
    (b_dir / "Model.xlsx").write_bytes(files.model_v2.read_bytes())
    rep = sync(b, "Bob")
    assert "2 cell changes" in rep.uploaded[0] and "3 places in documents to update, 2 to check" in rep.uploaded[0]


def test_cli_init_and_sync(server, team, tmp_path, monkeypatch, capsys):
    alice, _, _, pid, _ = team
    folder = tmp_path / "cli"
    monkeypatch.setenv("RELAY_TOKEN", alice.access_token(pid, can_write=True))
    assert sync_main(["init", str(folder), "--server", server, "--project", pid]) == 0
    assert "as Alice" in capsys.readouterr().out
    assert "token" not in (folder / ".relay" / "config.json").read_text()  # env token not written to disk
    (folder / "a.txt").write_bytes(b"x")
    import os

    os.utime(folder / "a.txt", (time.time() - 60, time.time() - 60))
    assert sync_main(["sync", str(folder)]) == 0
    assert "uploaded a.txt v1" in capsys.readouterr().out
    assert sync_main(["status", str(folder)]) == 0
    assert "a.txt: v1 by Alice - in sync" in capsys.readouterr().out


def test_write_is_visible_to_collaborator_immediately(server, team):
    """Regression: the response used to be sent before the commit, so an immediate read by a
    collaborator could miss the write (seen in CI on Linux)."""
    import httpx

    alice, bob, _, pid, _ = team
    with httpx.Client(base_url=server, headers=alice.h) as a, httpx.Client(base_url=server, headers=bob.h) as b:
        for i in range(30):
            r = a.post(f"/v1/projects/{pid}/log", json={"text": f"note {i}"})
            assert r.status_code == 201
            items = b.get(f"/v1/projects/{pid}/log").json()["items"]
            assert len(items) == i + 1, f"write {i} not visible yet"


def test_bad_token_is_reported(server, team, tmp_path, monkeypatch):
    _, _, _, pid, _ = team
    monkeypatch.setenv("RELAY_TOKEN", "rly_a_wrong")
    with pytest.raises(SystemExit) as e:
        sync_main(["init", str(tmp_path / "x"), "--server", server, "--project", pid])
    assert "rejected the token" in str(e.value)


def _set_aside(app, what):
    from sqlalchemy import select

    from relay_api.models import Artifact, utcnow

    with app.state.transaction() as db:
        art = db.scalar(select(Artifact))
        if what == "renamed":
            art.name = "New name.txt"
        else:
            setattr(art, f"{what}_at", utcnow())


@pytest.mark.parametrize("what", ["archived", "deleted", "renamed"])
def test_a_file_set_aside_in_relay_is_not_uploaded_again(pair, app, what):
    a, b, a_dir, b_dir, alice, _, pid = pair
    (a_dir / "Notes.txt").write_bytes(b"v1")
    sync(a, "Alice")
    _set_aside(app, what)
    (a_dir / "Notes.txt").write_bytes(b"my later edit")
    for _ in range(2):
        rep = sync(a, "Alice")
        assert not rep.uploaded and "archived, deleted or renamed" in " ".join(rep.warnings)
    assert (a_dir / "Notes.txt").read_bytes() == b"my later edit"
    names = [f["name"] for f in alice.get(f"/v1/projects/{pid}/state").json()["files"]]
    assert names == (["New name.txt"] if what == "renamed" else [])
    if what != "renamed":  # a folder that never synced it before can't bring it back either
        (b_dir / "Notes.txt").write_bytes(b"old copy")
        rep = sync(b, "Bob")
        assert not rep.uploaded and "Nothing was saved" in " ".join(rep.warnings)
