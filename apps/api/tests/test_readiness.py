"""The "ready to send" check on a deck or write-up."""

import html
import re

from fastapi.testclient import TestClient
from sqlalchemy import select

from relay_api.models import Artifact

from test_connector import call, err, ok, world  # noqa: F401
from test_lifecycle import fid, go, pair  # noqa: F401
from test_provenance import pick, tab
from test_web import _csrf, _project_id, _signup
from test_workbench import _upload, files, sphere  # noqa: F401


def check(c, pid, file="Deck.pptx"):
    a = fid(c, pid, file)
    r = c.post(f"/p/{pid}/files/{a}/ready", data={"csrf": _csrf(c.get(f"/p/{pid}").text)}, follow_redirects=False)
    assert r.headers["location"] == f"/p/{pid}?file={a}&tab=ready", r.headers["location"]
    return shown(c, pid, file)


def shown(c, pid, file="Deck.pptx"):
    page = html.unescape(c.get(f"/p/{pid}?file={fid(c, pid, file)}&tab=ready").text)
    return page.split('aria-label="File details"')[1].split("</aside>")[0]


def fixed_deck(path, tmp_path):
    from pptx import Presentation

    prs = Presentation(str(path))
    for s in prs.slides:
        for sh in s.shapes:
            for p in sh.text_frame.paragraphs if sh.has_text_frame else []:
                for r in p.runs:
                    if "FY2028" not in r.text:
                        r.text = r.text.replace("$420m", "$365m").replace("$62", "$51")
        if s.has_notes_slide:
            s.notes_slide.notes_text_frame.text = s.notes_slide.notes_text_frame.text.replace("$62", "$51")
    prs.save(tmp_path / "f.pptx")
    return (tmp_path / "f.pptx").read_bytes()


def test_old_numbers_and_unagreed_changes_mean_not_ready(pair, files, tmp_path):  # noqa: F811
    a, b, pid = pair
    assert 'Press "Ready to send?"' in shown(a, pid)
    out = check(a, pid)
    assert "<strong>Not ready</strong>" in out and "Deck.pptx v1, Model.xlsx v2" in out
    assert "slide 1 says $420m, and the model now says $365m" in out
    assert "No teammate has agreed with version 2 of Model.xlsx" in out
    # Bo is asked for the agreement if Ann saved it, and the other way round: never the saver.
    assert ("Agree with version 2" in shown(a, pid)) != ("Agree with version 2" in shown(b, pid))

    _upload(a, pid, "Deck.pptx", fixed_deck(files.deck, tmp_path), 1)
    out = shown(a, pid)
    assert "Out of date." in out and "Deck.pptx v1 is now Deck.pptx v2" in out
    out = check(a, pid)
    assert "$420m, and the model" not in out and "Not ready" in out  # the agreement is still missing
    saver, other = (a, b) if "Agree with version 2" in shown(b, pid) else (b, a)
    go(other, f"/p/{pid}/files/{fid(a, pid, 'Model.xlsx')}/v/2/agree")
    assert "an agreement, a question" in shown(a, pid)
    out = check(b, pid)
    assert "Nothing stands in the way" in out and "Worth a look" in out  # slide 6 still needs a person


def test_questions_and_editing_are_things_to_look_at(pair):  # noqa: F811
    a, b, pid = pair
    go(b, f"/p/{pid}/post", text="/question Is the FY27 guide final?")
    go(b, f"/p/{pid}/editing/{fid(a, pid, 'Model.xlsx')}")
    look = check(a, pid).split("Worth a look")[1]
    assert "Is the FY27 guide final?" in look and "is editing Model.xlsx" in look
    go(b, f"/p/{pid}/post", text="/question Another one?")
    assert "Out of date." in shown(a, pid)


def test_a_note_or_someone_editing_does_not_make_it_out_of_date(pair):  # noqa: F811
    a, b, pid = pair
    check(a, pid)
    go(b, f"/p/{pid}/post", text="just a note")
    go(b, f"/p/{pid}/editing/{fid(a, pid, 'Model.xlsx')}")
    assert "Out of date." not in shown(a, pid)


def test_confirming_a_number_clears_it(pair):  # noqa: F811
    a, _, pid = pair
    assert "2 numbers need a person" in check(a, pid)
    n = pick(tab(a, pid, "Deck.pptx"), "slide 5")
    go(a, f"/p/{pid}/files/{fid(a, pid, 'Deck.pptx')}/source", number=n, choice="cell", model="Model.xlsx", cell="Assumptions!C7")
    assert "Out of date." in shown(a, pid)
    assert "1 number needs a person" in check(a, pid)


def test_alone_in_a_project_an_agreement_is_not_required(app, files):  # noqa: F811
    a = TestClient(app)
    _signup(a, "alice")
    pid = _project_id(a)
    _upload(a, pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    _upload(a, pid, "Model.xlsx", files.model_v2.read_bytes(), 1)
    _upload(a, pid, "Notes.md", b"FY2027 base EBITDA is $365m", 0)
    out = check(a, pid, "Notes.md")
    assert "Nothing stands in the way" in out and "no teammate here who could" in out and "1 of 1 numbers match" in out


def test_it_never_blocks_a_download_and_survives_odd_files(pair):  # noqa: F811
    a, _, pid = pair
    check(a, pid)
    assert a.get(f"/p/{pid}/files/{fid(a, pid, 'Deck.pptx')}/download").status_code == 200
    _upload(a, pid, "Broken.docx", b"nope", 0)
    assert "read%20Broken.docx" in go(a, f"/p/{pid}/files/{fid(a, pid, 'Broken.docx')}/ready")
    assert "reads%20numbers%20in" in go(a, f"/p/{pid}/files/{fid(a, pid, 'Model.xlsx')}/ready")


def test_viewers_see_the_result_but_do_not_run_it(pair, app):  # noqa: F811
    a, _, pid = pair
    r = a.post(f"/p/{pid}/invite", data={"csrf": _csrf(a.get(f"/p/{pid}").text), "role": "viewer"})
    path = "/invite/" + re.search(r"/invite/(rly_i_[\w-]+)", r.text)[1]
    v = TestClient(app)
    _signup(v, "vic")
    v.post(path, data={"csrf": _csrf(v.get(path).text)})
    check(a, pid)
    assert "Not ready" in shown(v, pid) and "Agree with version" not in shown(v, pid)
    assert "Viewers" in go(v, f"/p/{pid}/files/{fid(a, pid, 'Deck.pptx')}/ready")


def test_an_ai_can_run_it_and_leaves_nothing_behind(server, world, app):  # noqa: F811
    out = ok(call(server, world["read_tok"], "check_ready_to_send", {"project_id": world["pid"], "file": "Deck.pptx"}))
    assert out["ready"] is False and out["checked"] == ["Deck.pptx v1", "Model.xlsx v2"]
    assert any("$420m" in x["text"] for x in out["stop"]) and any(x["kind"] == "unagreed" for x in out["stop"])
    with app.state.transaction() as db:
        assert db.scalar(select(Artifact).where(Artifact.name == "Deck.pptx")).ready_check is None
    assert err(call(server, world["eve_tok"], "check_ready_to_send", {"project_id": world["pid"], "file": "Deck.pptx"})).endswith("Project not found.")
