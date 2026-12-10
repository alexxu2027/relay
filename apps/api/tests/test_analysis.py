"""C3: upload-time change checks through the API, on the synthetic Sphere files."""

import pytest

from relay_artifacts import synthetic


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    return synthetic.build(tmp_path_factory.mktemp("syn"))


def _open_items(user, pid):
    return [i for i in user.get(f"/v1/projects/{pid}/log").json()["items"] if i["kind"] == "open_item"]


def test_model_v2_upload_flags_stale_deck_and_writeup(team, files):
    alice, bob, _, pid, _ = team
    alice.upload(pid, "Deck.pptx", files.deck.read_bytes(), 0)
    alice.upload(pid, "Writeup.docx", files.writeup.read_bytes(), 0)
    r1 = alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    assert r1.json()["analysis_summary"] == "First version; nothing to compare yet."

    r2 = bob.upload(pid, "Model.xlsx", files.model_v2.read_bytes(), 1, note="cut base EBITDA")
    assert r2.status_code == 201
    body = r2.json()
    assert body["analysis_status"] == "done"
    assert "2 cell change(s)" in body["analysis_summary"] and "5 place(s) in documents to update, 2 to check" in body["analysis_summary"]

    items = _open_items(alice, pid)
    assert len(items) == 1
    t = items[0]["text"]
    assert items[0]["via"] == "system" and items[0]["status"] == "open"
    for expected in [
        "Deck.pptx slide 1 still says $420m (now $365m)",
        "Deck.pptx slide 2 still says $62 (now $51)",
        "Deck.pptx slide 2 speaker notes still says $62 (now $51)",
        "Needs a person to check: Deck.pptx slide 5 $420m; Deck.pptx slide 6 table row 2, column 2 $420m",
        "Writeup.docx para 2 still says $420,000,000 (now $365m)",
        "Writeup.docx para 3 still says $62 (now $51)",
        "Needs a person to check",
    ]:
        assert expected in t, t
    assert "para 4" not in t and "slide 3" not in t and "slide 4" not in t  # no false alarms
    assert "TextBox" not in t and "Title" not in t  # shape names mean nothing to people
    assert t.count("slide 2 still says $62") == 1  # body and notes are told apart, not listed twice

    # The other person's AI sees it in the brief without anyone forwarding anything.
    brief = alice.get(f"/v1/projects/{pid}/context").json()["brief_markdown"]
    assert "Model.xlsx v2, uploaded by Bob" in brief
    assert "still says $62 (now $51)" in brief

    detail = alice.get(f"/v1/projects/{pid}/files/{r2.json()['artifact_id']}/analysis").json()
    changed = {c["locator"]: (c["old_value"], c["new_value"]) for c in detail["analysis"]["changes"]}
    assert changed == {"Assumptions!C5": (420, 365), "Valuation!F20": (62, 51)}
    assert detail["analysis"]["documents_checked"] == ["Deck.pptx v1", "Writeup.docx v1"]


def test_deck_uploaded_after_model_change_is_checked(team, files):
    alice, bob, _, pid, _ = team
    alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    bob.upload(pid, "Model.xlsx", files.model_v2.read_bytes(), 1)
    assert _open_items(alice, pid) == []  # no documents yet
    r = alice.upload(pid, "Deck.pptx", files.deck.read_bytes(), 0)
    # slide 1 and slide 2 (body and notes) definite; slides 5 and 6 need review
    assert "3 place(s) in documents to update, 2 to check" in r.json()["analysis_summary"]
    (item,) = _open_items(alice, pid)
    assert "Old numbers from Model.xlsx v2" in item["text"] and "Deck.pptx slide 1" in item["text"]


def test_unrecalculated_model_is_called_out(team, files):
    alice, _, _, pid, _ = team
    alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    r = alice.upload(pid, "Model.xlsx", files.model_v2_stale.read_bytes(), 1)
    assert "1 formula result(s) may not be recalculated" in r.json()["analysis_summary"]


def test_unreadable_file_still_uploads(team, files):
    alice, _, _, pid, _ = team
    alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    r = alice.upload(pid, "Model.xlsx", b"this is not really a spreadsheet", 1)
    assert r.status_code == 201 and r.json()["version"] == 2 and r.json()["analysis_status"] == "failed"
    state = alice.get(f"/v1/projects/{pid}/state").json()
    assert state["files"][0]["version"] == 2


def test_other_file_types_are_skipped(team):
    alice, _, _, pid, _ = team
    r = alice.upload(pid, "photo.png", b"\x89PNG fake", 0)
    assert r.status_code == 201 and r.json()["analysis_status"] == "skipped"


def test_analysis_respects_access(team, files):
    alice, _, eve, pid, _ = team
    aid = alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0).json()["artifact_id"]
    assert eve.get(f"/v1/projects/{pid}/files/{aid}/analysis").status_code == 404
