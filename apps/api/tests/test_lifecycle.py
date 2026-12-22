"""Rename, archive, delete and restore, and emptying the trash."""

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from relay_api import lifecycle
from relay_api.models import Artifact, ArtifactVersion, LogItem, Project, utcnow

from relay_artifacts import synthetic

from test_connector import call, err, ok, world  # noqa: F401  (world is a fixture)
from test_web import _csrf, _project_id, _signup
from test_workbench import _upload, files, sphere  # noqa: F401  (fixtures)


def go(c, url, page="/", **data):
    """Send a form the way a person would. Returns what the page then says."""
    r = c.post(url, data={"csrf": _csrf(c.get(page).text), **data}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return r.headers["location"]


def fid(c, pid, name):
    html = c.get(f"/p/{pid}").text
    m = re.search(r'file=([0-9a-f-]{36})">\s*<span[^>]*>' + re.escape(name) + "<", html)
    return m and m[1]


@pytest.fixture
def pair(app, sphere):  # noqa: F811
    """Alice (owner) with the Sphere project, and Bob as an editor."""
    a, pid = sphere
    r = a.post(f"/p/{pid}/invite", data={"csrf": _csrf(a.get(f"/p/{pid}").text), "role": "editor"})
    path = "/invite/" + re.search(r"/invite/(rly_i_[\w-]+)", r.text)[1]
    b = TestClient(app)
    _signup(b, "bob", next_url=path)
    b.post(path, data={"csrf": _csrf(b.get(path).text)})
    return a, b, pid


def test_rename_a_project(pair):
    a, b, pid = pair
    assert "msg=" in go(a, f"/p/{pid}/rename", name="Sphere 2")
    assert "Sphere 2" in a.get("/").text
    assert "err=" in go(b, f"/p/{pid}/rename", name="Mine")
    assert "err=" in go(a, f"/p/{pid}/rename", name="   ")


def test_an_archived_project_is_read_only_until_brought_back(pair, app):
    a, b, pid = pair
    assert "err=" in go(b, f"/p/{pid}/archive")
    go(a, f"/p/{pid}/archive")
    page = b.get(f"/p/{pid}").text
    assert "archived, read-only" in page and "+ Add a file" not in page and 'id="wb-note"' not in page
    assert "archived" in go(b, f"/p/{pid}/post", text="hello")
    assert "archived" in go(a, f"/p/{pid}/post", text="hello")
    assert "Archived projects (1)" in a.get("/").text
    go(a, f"/p/{pid}/archive", archived="false")
    assert "msg=" in go(b, f"/p/{pid}/post", text="hello")


def test_delete_and_restore_a_project(pair, app):
    a, b, pid = pair
    assert "err=" in go(b, f"/p/{pid}/delete", name="Sphere")
    assert "match" in go(a, f"/p/{pid}/delete", name="Spher")
    assert a.get(f"/p/{pid}").status_code == 200
    assert go(a, f"/p/{pid}/delete", name=" sphere ").startswith("/?msg=")
    for c in (a, b):
        assert c.get(f"/p/{pid}").status_code == 404
        assert c.get(f"/p/{pid}/live").status_code == 404
        assert f'href="/p/{pid}"' not in c.get("/").text
    assert "Trash (1)" in a.get("/").text and "Trash" not in b.get("/").text
    assert "err=" in go(b, f"/p/{pid}/restore")
    go(a, f"/p/{pid}/restore")
    assert b.get(f"/p/{pid}").status_code == 200


def test_an_invite_to_a_deleted_project_is_dead(app):
    a, eve = TestClient(app), TestClient(app)
    _signup(a, "alice")
    pid = _project_id(a)
    r = a.post(f"/p/{pid}/invite", data={"csrf": _csrf(a.get("/").text), "role": "editor"})
    path = "/invite/" + re.search(r"/invite/(rly_i_[\w-]+)", r.text)[1]
    with app.state.transaction() as db:
        name = db.scalar(select(Project.name))
    go(a, f"/p/{pid}/delete", name=name)
    _signup(eve, "eve")
    assert eve.get(path).status_code == 404
    assert "err=" in go(eve, path)


def test_archiving_a_file_takes_it_out_of_the_list_and_the_checks(pair, app):
    a, b, pid = pair
    deck = fid(a, pid, "Deck.pptx")
    assert "Deck.pptx slide" in a.get(f"/p/{pid}?view=setup").text  # its old numbers are in the brief
    go(b, f"/p/{pid}/files/{deck}/archive")
    page = a.get(f"/p/{pid}?view=setup").text
    assert fid(a, pid, "Deck.pptx") is None
    assert "Archived and deleted files" in page and "Deck.pptx slide" not in page
    assert a.get(f"/p/{pid}/files/{deck}/download").status_code == 200  # still downloadable
    assert "is%20archived" in a.post(f"/p/{pid}/files", data={"csrf": _csrf(page), "expected_version": "0"}, files={"file": ("deck.pptx", b"x")}, follow_redirects=False).headers["location"]
    go(b, f"/p/{pid}/files/{deck}/restore")
    assert fid(a, pid, "Deck.pptx") == deck
    assert "Deck.pptx slide" in a.get(f"/p/{pid}?view=setup").text  # checked again


def test_archiving_the_model_closes_its_checklist(pair, app):
    a, _, pid = pair
    model = fid(a, pid, "Model.xlsx")
    go(a, f"/p/{pid}/files/{model}/archive")
    with app.state.transaction() as db:
        assert not db.scalars(select(LogItem).where(LogItem.kind == "open_item", LogItem.status == "open")).all()
    go(a, f"/p/{pid}/files/{model}/restore")
    with app.state.transaction() as db:
        items = db.scalars(select(LogItem).where(LogItem.kind == "open_item", LogItem.status == "open")).all()
        assert len(items) == 1 and "restored" in items[0].reason


def test_only_an_owner_deletes_a_file_and_its_name_can_be_used_again(pair, app):
    a, b, pid = pair
    deck = fid(a, pid, "Deck.pptx")
    assert "owner" in go(b, f"/p/{pid}/files/{deck}/delete", name="Deck.pptx")
    assert "match" in go(a, f"/p/{pid}/files/{deck}/delete", name="Deck")
    go(a, f"/p/{pid}/files/{deck}/delete", name="Deck.pptx")
    assert a.get(f"/p/{pid}/files/{deck}/download").status_code == 404
    assert "owner" in go(b, f"/p/{pid}/files/{deck}/restore")
    _upload(b, pid, "Deck.pptx", b"a new one", 0)
    assert "another" in go(a, f"/p/{pid}/files/{deck}/restore")
    go(b, f"/p/{pid}/files/{fid(b, pid, 'Deck.pptx')}/rename", name="Deck B.pptx")
    go(a, f"/p/{pid}/files/{deck}/restore")
    assert fid(a, pid, "Deck.pptx") == deck and fid(a, pid, "Deck B.pptx")


def test_a_file_someone_else_is_editing_stays(pair):
    a, b, pid = pair
    deck = fid(a, pid, "Deck.pptx")
    go(b, f"/p/{pid}/editing/{deck}")
    assert "is%20editing" in go(a, f"/p/{pid}/files/{deck}/archive")
    assert "is%20editing" in go(a, f"/p/{pid}/files/{deck}/delete", name="Deck.pptx")


def test_renaming_a_document_keeps_its_open_places_and_ticks(pair, app):
    a, _, pid = pair
    deck = fid(a, pid, "Deck.pptx")
    before = re.findall(r'aria-pressed="(\w+)" aria-label="[^:]*: Deck.pptx', a.get(f"/p/{pid}?file={deck}&tab=stale").text)
    m = re.search(r'/stale/([0-9a-f-]+)">.*?name="key" value="([^"]+)"', a.get(f"/p/{pid}?file={deck}&tab=stale").text, re.S)
    go(a, f"/p/{pid}/stale/{m[1]}", key=m[2], done="true")
    assert "msg=" in go(a, f"/p/{pid}/files/{deck}/rename", name="Pitch deck")  # the ending is kept
    page = a.get(f"/p/{pid}?file={deck}&tab=stale").text
    after = re.findall(r'aria-pressed="(\w+)" aria-label="[^:]*: Pitch deck.pptx', page)
    assert len(after) == len(before) > 1 and after.count("true") == 1
    assert "Deck.pptx" not in a.get(f"/p/{pid}?view=setup").text.split('id="brief"')[1].split("## New since")[0].split("## Recent changes")[0]


@pytest.mark.parametrize("name, why", [("Model.pptx", "type"), ("Writeup.docx", "type"), ("a/b:c.xlsx", "not%20allowed"), ("", "not%20allowed")])
def test_bad_renames(pair, name, why):
    a, _, pid = pair
    model = fid(a, pid, "Model.xlsx")
    assert why in go(a, f"/p/{pid}/files/{model}/rename", name=name)
    _upload(a, pid, "Other.xlsx", b"x", 0)
    assert "already" in go(a, f"/p/{pid}/files/{model}/rename", name="other.xlsx")


def test_other_projects_files_are_out_of_reach(pair, app):
    a, _, pid = pair
    deck = fid(a, pid, "Deck.pptx")
    eve = TestClient(app)
    _signup(eve, "eve")
    mine = _project_id(eve)
    for what in ("rename", "archive", "delete", "restore"):
        assert "err=" in go(eve, f"/p/{mine}/files/{deck}/{what}", name="Deck.pptx")
        assert "err=" in go(eve, f"/p/{pid}/files/{deck}/{what}", name="Deck.pptx")
        assert "err=" in go(eve, f"/p/{pid}/{what}", name="Sphere")
    assert fid(a, pid, "Deck.pptx") == deck


def test_an_ai_cannot_see_set_aside_files_or_manage_anything(server, world, app):  # noqa: F811
    pid, tok = world["pid"], world["write_tok"]
    names = call(server, tok, None)
    assert not [n for n in names if re.search("archive|delete|rename|restore", n)]
    with app.state.transaction() as db:
        art = db.scalar(select(Artifact).where(Artifact.name == "Model.xlsx"))
        art.archived_at = utcnow()
    assert "No file named" in err(call(server, tok, "open_file", {"project_id": pid, "file": "Model.xlsx"}))
    assert "Model.xlsx" not in [f["name"] for f in ok(call(server, tok, "get_project_context", {"project_id": pid}))["files"]]
    with app.state.transaction() as db:
        db.scalar(select(Project).where(Project.name.like("Sphere%"))).archived_at = utcnow()
    assert "archived" in err(call(server, tok, "publish_finding", {"project_id": pid, "text": "x", "reason": "r", "idempotency_key": "z"}))
    with app.state.transaction() as db:
        db.scalar(select(Project).where(Project.name.like("Sphere%"))).deleted_at = utcnow()
    assert "not found" in err(call(server, tok, "get_project_context", {"project_id": pid})).lower()


def _purge(app, days):
    return lifecycle.purge(app.state.transaction, app.state.storage, utcnow() + timedelta(days=days))


def test_the_trash_is_emptied_after_30_days_and_shared_contents_survive(pair, app):
    a, _, pid = pair
    _upload(a, pid, "Notes.txt", b"only here", 0)
    _upload(a, pid, "Copy.txt", b"in two places", 0)
    other = _project_id(a, name="Other")
    _upload(a, other, "Copy.txt", b"in two places", 0)
    st = app.state.storage
    n = len(list(st.iter_keys()))
    go(a, f"/p/{pid}/files/{fid(a, pid, 'Notes.txt')}/delete", name="Notes.txt")
    assert _purge(app, 29) == {"trashed_projects": 0, "trashed_files": 0, "stored_contents": 0}
    assert _purge(app, 31) == {"trashed_projects": 0, "trashed_files": 1, "stored_contents": 1}
    assert len(list(st.iter_keys())) == n - 1
    assert a.get(f"/p/{pid}").status_code == 200  # the history that mentions it still opens
    go(a, f"/p/{pid}/delete", name="Sphere")
    assert _purge(app, 31)["trashed_projects"] == 1
    assert len(list(st.iter_keys())) == 1  # only the shared one, which the other project still uses
    assert a.get(f"/p/{other}/files/{fid(a, other, 'Copy.txt')}/download").content == b"in two places"
    with app.state.transaction() as db:
        assert db.scalar(select(func.count()).select_from(ArtifactVersion)) == 1


def test_the_hourly_cleanup_empties_the_trash(pair, app):
    a, _, pid = pair
    go(a, f"/p/{pid}/delete", name="Sphere")
    with app.state.transaction() as db:
        db.scalar(select(Project)).deleted_at = utcnow() - timedelta(days=31)
    out = app.state.cleanup.run_once()
    assert out["ok"] and out["deleted"]["trashed_projects"] == 1


def test_after_adding_a_file_it_is_the_one_shown(pair):
    a, _, pid = pair
    deck = fid(a, pid, "Deck.pptx")
    page = a.get(f"/p/{pid}").text
    r = a.post(f"/p/{pid}/files", data={"csrf": _csrf(page), "expected_version": "0"}, files={"file": ("New.txt", b"n")},
               headers={"referer": f"http://testserver/p/{pid}?view=log&file={deck}&tab=stale"}, follow_redirects=False)
    assert r.headers["location"].startswith(f"/p/{pid}?view=log&file={fid(a, pid, 'New.txt')}&msg=")


def test_places_are_counted_once_after_a_checklist_is_replaced(pair):
    a, _, pid = pair
    model = fid(a, pid, "Model.xlsx")
    count = lambda: re.search(r"Out of date \((\d+)\)", a.get(f"/p/{pid}?file={model}").text)[1]  # noqa: E731
    before = count()
    go(a, f"/p/{pid}/files/{model}/archive")
    go(a, f"/p/{pid}/files/{model}/restore")
    assert count() == before


def test_a_backup_with_archived_and_deleted_things_restores(pair, app, tmp_path):
    from relay_api.backup import backup, verify

    a, _, pid = pair
    go(a, f"/p/{pid}/files/{fid(a, pid, 'Writeup.docx')}/archive")
    go(a, f"/p/{pid}/files/{fid(a, pid, 'Deck.pptx')}/delete", name="Deck.pptx")
    backup(app.state.engine, app.state.storage, tmp_path / "b")
    verify(tmp_path / "b")


def test_a_closed_checklist_only_says_fixed_when_it_was(pair):
    a, _, pid = pair
    model = fid(a, pid, "Model.xlsx")
    go(a, f"/p/{pid}/files/{model}/archive")
    page = a.get(f"/p/{pid}").text
    assert "all fixed" not in page and '<span class="pill grey">closed</span>' in page
