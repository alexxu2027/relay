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
    assert "Model.xlsx v2, saved by Bob" in brief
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


def test_documents_lagging_several_versions_are_still_caught(team, files, tmp_path):
    """The live file test (2026-12-10): v1 420, v2 365, then an AI saved v3 at 400 while the deck
    and write-up still quoted v1. Checking only v2 to v3 found nothing; now any earlier value
    counts, and the new check replaces the old one (which suggested the outdated $365m)."""
    alice, bob, _, pid, _ = team
    alice.upload(pid, "Deck.pptx", files.deck.read_bytes(), 0)
    alice.upload(pid, "Writeup.docx", files.writeup.read_bytes(), 0)
    alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    bob.upload(pid, "Model.xlsx", files.model_v2.read_bytes(), 1)
    (old,) = _open_items(alice, pid)

    v3 = synthetic._model(tmp_path / "Model_v3.xlsx", 400, bold_title=True, cached_target=58)
    r = alice.upload(pid, "Model.xlsx", v3.read_bytes(), 2, note="Guidance looks conservative")
    assert "5 place(s) in documents to update, 2 to check" in r.json()["analysis_summary"], r.json()["analysis_summary"]

    items = {i["number"]: i for i in _open_items(alice, pid)}
    old_now, new = items[old["number"]], max(items.values(), key=lambda i: i["number"])
    assert old_now["status"] == "resolved" and old_now["review_reason"] == f"replaced by #{new['number']}"
    assert new["status"] == "open"
    for expected in [
        "Deck.pptx slide 1 still says $420m (now $400m)",
        "Deck.pptx slide 2 still says $62 (now $58)",
        "Writeup.docx para 2 still says $420,000,000 (now $400m)",
    ]:
        assert expected in new["text"], new["text"]
    assert "$365m" not in new["text"] and "$51" not in new["text"]
    assert "para 4" not in new["text"] and "slide 3" not in new["text"]  # still no false alarms


def test_a_value_that_came_back_is_current_again(team, files, tmp_path):
    alice, bob, _, pid, _ = team
    alice.upload(pid, "Deck.pptx", files.deck.read_bytes(), 0)
    alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    bob.upload(pid, "Model.xlsx", files.model_v2.read_bytes(), 1)
    back = synthetic._model(tmp_path / "Model_back.xlsx", 420, bold_title=False, cached_target=62)
    r = alice.upload(pid, "Model.xlsx", back.read_bytes(), 2)
    assert "no document still quotes the old numbers" in r.json()["analysis_summary"]
    (item,) = _open_items(alice, pid)
    assert item["status"] == "resolved" and "nothing left to update" in item["review_reason"]


def test_saving_a_fixed_document_ticks_its_places_and_does_not_repeat_them(team, files):
    """Nobody should have to tell Relay what its own files already show (scorecard goal 2)."""
    import io

    from pptx import Presentation

    alice, bob, _, pid, _ = team
    alice.upload(pid, "Deck.pptx", files.deck.read_bytes(), 0)
    alice.upload(pid, "Model.xlsx", files.model_v1.read_bytes(), 0)
    bob.upload(pid, "Model.xlsx", files.model_v2.read_bytes(), 1)
    prs = Presentation(io.BytesIO(files.deck.read_bytes()))
    for n, slide in enumerate(prs.slides, 1):
        for shape in slide.shapes:
            if shape.has_text_frame and n in (1, 2):
                for p in shape.text_frame.paragraphs:
                    for run in p.runs:
                        run.text = run.text.replace("$420m", "$365m").replace("$62", "$51")
    out = io.BytesIO()
    prs.save(out)
    alice.upload(pid, "Deck.pptx", out.getvalue(), 1, note="new numbers")

    items = [i for i in _open_items(alice, pid) if i["status"] == "open"]
    assert len(items) == 1, items  # the deck's check repeats nothing already listed
    done = set(items[0]["source"]["done"])
    assert {k.split("|")[0] for k in done} == {"Deck.pptx"} and len(done) == 2  # slide 1 and slide 2 body
    brief = alice.get(f"/v1/projects/{pid}/context").json()["brief_markdown"]
    line = next(x for x in brief.splitlines() if x.startswith(f"- #{items[0]['number']} "))
    assert "slide 1 still says" not in line and "speaker notes still says $62" in line  # notes not fixed yet
    assert "(2 already fixed.)" in line
