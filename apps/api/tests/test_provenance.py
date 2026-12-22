"""The Numbers tab: where each number in a deck or write-up comes from."""

import html
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from relay_api.models import ArtifactVersion, NumberLink

from relay_artifacts import synthetic

from test_connector import call, err, ok, world  # noqa: F401
from test_lifecycle import fid, go, pair  # noqa: F401
from test_web import _csrf, _project_id, _signup
from test_workbench import _upload, files, sphere  # noqa: F401


def tab(c, pid, file, n=""):
    """The Numbers tab. Without a picked number, the lists behind every filter, one after another."""
    base = f"/p/{pid}?file={fid(c, pid, file)}&tab=numbers"
    if n:
        return html.unescape(c.get(f"{base}&n={n}").text)
    first = html.unescape(c.get(base).text)
    return first + "".join(html.unescape(c.get(f"{base}&show={s}").text) for s in ("old", "check", "none", "match", "outside") if f"&show={s}" in first)


def listed(page):
    return re.findall(r'&n=([0-9a-f]{16})"[^>]*>([^<]+)</a></td><td class="muted">([^<]+)</td><td><span class="pill \w+">([^<]+)<', page)


def pick(page, place, text="$420m"):
    return next(i for i, t, p, _ in listed(page) if p == place and t == text)


def test_every_number_has_a_mark(pair):  # noqa: F811
    a, _, pid = pair
    got = {(p, t): s for _, t, p, s in listed(tab(a, pid, "Deck.pptx"))}
    assert got[("slide 1", "$420m")] == "out of date"
    assert got[("slide 3", "$300m")] == got[("slide 4", "$420m")] == "matches"
    assert got[("slide 5", "$420m")] == "check this one"
    assert "Numbers</a>" not in a.get(f"/p/{pid}?file={fid(a, pid, 'Model.xlsx')}").text  # only for documents


def test_the_details_say_where_who_and_why(pair):  # noqa: F811
    a, _, pid = pair
    page = tab(a, pid, "Deck.pptx")
    fourth = pick(page, "slide 4")
    page = tab(a, pid, "Deck.pptx", pick(page, "slide 1"))
    card = page.split('id="picked"')[1].split("Click a number")[0]
    assert "Assumptions!C5" in card and "$365m" in card and "Last changed by" in card and "in v2" in card and "Nobody has agreed yet" in card
    page = tab(a, pid, "Deck.pptx", fourth)
    assert "Unchanged since the first version" in page.split('id="picked"')[1]


def test_a_confirmed_source_is_remembered_in_the_next_version(pair, app, files):  # noqa: F811
    a, b, pid = pair
    page = tab(a, pid, "Deck.pptx")
    n, deck = pick(page, "slide 5"), fid(a, pid, "Deck.pptx")
    url = f"/p/{pid}/files/{deck}/source"
    assert "msg=" in go(b, url, number=n, choice="cell", model="Model.xlsx", cell="Assumptions!C7")
    page = tab(a, pid, "Deck.pptx", n)
    assert "Confirmed by" in page and "bob" in page.split("Confirmed by")[1][:30].lower()
    _upload(a, pid, "Deck.pptx", files.deck.read_bytes() + b"", 1)  # identical: still v1
    with app.state.transaction() as db:
        assert db.scalar(select(func.count()).select_from(NumberLink)) == 1
    go(a, url, number=n, choice="outside")
    assert "not from a model" in tab(a, pid, "Deck.pptx", n).split('id="picked"')[1][:400]
    go(a, url, number=n, choice="clear")
    assert "Confirmed by" not in tab(a, pid, "Deck.pptx", n)


@pytest.mark.parametrize("data, why", [
    ({"choice": "cell", "model": "Model.xlsx", "cell": "Nope!A1"}, "no%20number"),
    ({"choice": "cell", "model": "Model.xlsx", "cell": "Assumptions!A5"}, "no%20number"),
    ({"choice": "cell", "model": "Model.xlsx", "cell": ""}, "no%20number"),
    ({"choice": "cell", "model": "Other.xlsx", "cell": "A1"}, "no%20model"),
    ({"choice": "whatever"}, "Pick"),
    ({"choice": "outside", "number": "0000000000000000"}, "any%20more"),
])
def test_bad_choices_save_nothing(pair, app, data, why):  # noqa: F811
    a, _, pid = pair
    n = pick(tab(a, pid, "Deck.pptx"), "slide 5")
    assert why in go(a, f"/p/{pid}/files/{fid(a, pid, 'Deck.pptx')}/source", **({"number": n} | data))
    with app.state.transaction() as db:
        assert not db.scalar(select(func.count()).select_from(NumberLink))


def test_outsiders_and_viewers_cannot_confirm(pair, app):  # noqa: F811
    a, _, pid = pair
    n, deck = pick(tab(a, pid, "Deck.pptx"), "slide 5"), fid(a, pid, "Deck.pptx")
    eve = TestClient(app)
    _signup(eve, "eve")
    assert "not%20found" in go(eve, f"/p/{pid}/files/{deck}/source", number=n, choice="outside")
    r = a.post(f"/p/{pid}/invite", data={"csrf": _csrf(a.get(f"/p/{pid}").text), "role": "viewer"})
    path = "/invite/" + re.search(r"/invite/(rly_i_[\w-]+)", r.text)[1]
    eve.post(path, data={"csrf": _csrf(eve.get(path).text)})
    assert "This is the right cell" not in tab(eve, pid, "Deck.pptx", n)
    assert "Viewers" in go(eve, f"/p/{pid}/files/{deck}/source", number=n, choice="outside")


def test_files_that_cannot_be_read_say_so(app):
    a = TestClient(app)
    _signup(a, "alice")
    pid = _project_id(a)
    _upload(a, pid, "Broken.pptx", b"not a deck", 0)
    assert "can't read Broken.pptx" in tab(a, pid, "Broken.pptx")
    _upload(a, pid, "Notes.md", b"Revenue was $12.5m", 0)
    page = tab(a, pid, "Notes.md")
    assert "Add the Excel model" in page and listed(page)[0][3] == "no match"
    _upload(a, pid, "Bad.xlsx", b"nope", 0)
    assert "Bad.xlsx v1 can't be read" in tab(a, pid, "Notes.md")


def test_the_ai_tool_answers_the_same_and_changes_nothing(server, world, app):  # noqa: F811
    out = ok(call(server, world["read_tok"], "trace_numbers", {"project_id": world["pid"], "file": "Deck.pptx", "number": "$420m"}))
    first = out["numbers"][0]
    assert first["status"] == "old" and first["sources"][0]["cell"] == "Assumptions!C5"
    assert first["sources"][0]["last_change"]["by"].startswith("Bob")
    assert out["checked_against"] == ["Model.xlsx v2"]
    assert "reads numbers in" in err(call(server, world["read_tok"], "trace_numbers", {"project_id": world["pid"], "file": "Model.xlsx"}))
    assert err(call(server, world["eve_tok"], "trace_numbers", {"project_id": world["pid"], "file": "Deck.pptx"})).endswith("Project not found.")


def test_an_ai_connection_cannot_confirm(pair, app):  # noqa: F811
    from types import SimpleNamespace

    from relay_api import provenance
    from relay_api import services as svc
    from relay_api.errors import Forbidden
    from relay_api.models import User

    a, _, pid = pair
    with app.state.transaction() as db:
        actor = svc.Actor(user=db.scalar(select(User)), via="connector", token=SimpleNamespace(kind="access"))
        with pytest.raises(Forbidden):
            provenance.confirm(db, app.state.storage, actor, pid, fid(a, pid, "Deck.pptx"), "x", "outside")


def test_a_renamed_or_archived_model_is_handled(pair):  # noqa: F811
    a, _, pid = pair
    n, deck, model = pick(tab(a, pid, "Deck.pptx"), "slide 5"), fid(a, pid, "Deck.pptx"), fid(a, pid, "Model.xlsx")
    go(a, f"/p/{pid}/files/{deck}/source", number=n, choice="cell", model="Model.xlsx", cell="Assumptions!C7")
    go(a, f"/p/{pid}/files/{model}/rename", name="Sphere.xlsx")
    page = tab(a, pid, "Deck.pptx", n)
    assert "Confirmed by" in page and "in Sphere.xlsx" in page
    go(a, f"/p/{pid}/files/{model}/archive")
    assert "Add the Excel model" in tab(a, pid, "Deck.pptx", n)


def test_seeing_the_tab_twice_does_not_read_the_files_twice(pair, monkeypatch):  # noqa: F811
    from relay_api import provenance

    a, _, pid = pair
    tab(a, pid, "Deck.pptx")
    monkeypatch.setattr(provenance, "extract_workbook", lambda p: pytest.fail("read again"))
    monkeypatch.setattr(provenance, "extract_document", lambda p: pytest.fail("read again"))
    tab(a, pid, "Deck.pptx")


def test_history_and_confirmed_sources_follow_a_cell_past_an_inserted_row(app, tmp_path):
    from openpyxl import Workbook

    rows = [["FY2027 base EBITDA ($m)", 365], ["Net debt ($m)", 1650], ["12-month target price ($)", 62]]

    def save(name, rows):
        wb = Workbook()
        wb.active.title = "Model"
        for r in rows:
            wb.active.append(r)
        wb.save(tmp_path / name)
        return (tmp_path / name).read_bytes()

    c = TestClient(app)
    _signup(c, "hana")
    pid = _project_id(c)
    _upload(c, pid, "Notes.md", b"Our 12-month target price is $51.\n\nNet debt of $1,650m.", 0)
    _upload(c, pid, "Model.xlsx", save("1.xlsx", rows), 0)
    rows[2][1] = 51
    _upload(c, pid, "Model.xlsx", save("2.xlsx", rows), 1, note="Lower multiple")
    n = next(i for i, t, _, _ in listed(tab(c, pid, "Notes.md")) if t == "$51")
    assert "msg=" in go(c, f"/p/{pid}/files/{fid(c, pid, 'Notes.md')}/source", number=n, choice="cell", model="Model.xlsx", cell="Model!B3")
    rows.insert(1, ["Preferred stock ($m)", 90])
    _upload(c, pid, "Model.xlsx", save("3.xlsx", rows), 2, note="Added preferred stock")
    card = tab(c, pid, "Notes.md", n).split('id="picked"')[1]
    assert "Confirmed by" in card and "Model!B4" in card and "changed place" not in card
    assert "in v2" in card and "Lower multiple" in card
    with app.state.transaction() as db:
        ver = db.scalar(select(ArtifactVersion).where(ArtifactVersion.version == 3))
        assert ver.analysis["summary"].startswith("v3 vs v2: 2 cell changes; no document still quotes"), ver.analysis["summary"]
