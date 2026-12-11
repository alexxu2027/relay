"""Scorecard goals 1 and 2: trips out of chat, clicks on the page, and things told twice.

W1: Bob's AI saves a new model; Alice's AI catches up and fixes the deck and write-up; then
whatever is left is done the cheapest way the product allows. W2: both AIs edit the model
from the same version at once. The end state of each loop is fixed; only the path may change.
"""

import base64
import re

from scoring import score  # noqa: F401 (pytest fixture)
from harness import Steps, ToolFailed, b64, current_bytes, open_places, read_cells, replace_in_docx, replace_in_pptx, set_cells, sphere, still_says, tick_forms

# Chat tools for the steps that today need the page. When a round adds one, name it here and
# give the arguments; the loop then uses chat instead of the page. None means "page only".
# D5 (2026-12-11): the AI agrees for the person once they say so in chat.
CHAT_AGREE = ("agree_with_save", lambda pid, f: {"project_id": pid, "file": f["name"], "version": f["version"]})
# Round 4 (2026-12-11): the AI ticks checklist places once the person has looked at them in chat.
CHAT_TICK = ("mark_places_checked", lambda pid, number, keys: {"project_id": pid, "item_number": number, "places": keys})

BOB_REASON = "Updated the model for the Q3 guidance cut."


def _finish(person, pid: str, app, steps: Steps) -> int:
    """Do what is still left after the chat work, cheapest way first. Returns the number of
    things the person had to tell Relay that its own files already showed."""
    told_twice = 0
    ctx = person.chat("get_project_context", {"project_id": pid})
    to_agree = [f for f in ctx["files"] if f["uploaded_via"] == "connector" and f["version"] > 1
                and not f["agreed_by"] and f["uploaded_by"] != person.name]
    places = open_places(app, pid)
    page_open = False
    for f in to_agree:
        if CHAT_AGREE:
            person.chat(CHAT_AGREE[0], CHAT_AGREE[1](pid, f))
        else:
            if not page_open:
                person.visit(pid)
                page_open = True
            action = f"/p/{pid}/files/{f['artifact_id']}/v/{f['version']}/agree"
            assert not person.click(action)["err"]
    if places:
        seen = set()
        for p in places:
            same = (p["document"], p["locator"], p["matched_text"])
            if not still_says(app, pid, p) or same in seen:
                told_twice += 1  # Relay's own file already shows it fixed, or another checklist asks the same
            seen.add(same)
        if CHAT_TICK:
            by_item: dict[int, list[str]] = {}
            for p in places:
                by_item.setdefault(p["item_number"], []).append(p["key"])
            for number, keys in by_item.items():
                person.chat(CHAT_TICK[0], CHAT_TICK[1](pid, number, keys))
        else:
            if not page_open:
                person.visit(pid)
                page_open = True
            # The checklist lives in the file panel's "Out of date" tab.
            for href in sorted(set(re.findall(r'href="(/p/[^"]+tab=stale)"', person.look(pid)))):
                page = person.navigate(href)
                for action, key in tick_forms(page):  # each tick reloads the same panel
                    assert not person.click(action, {"key": key, "done": "true"})["err"]
    return told_twice


def test_w1_catch_up_and_fix(app, server, tmp_path, score):
    steps = Steps()
    w = sphere(app, server, tmp_path, steps)
    pid, alice, bob = w.pid, w.alice, w.bob

    # Bob's AI changes the model and saves it with a reason.
    bob.chat("open_file", {"project_id": pid, "file": "Model.xlsx", "include_content": True})
    bob.chat("save_file", {"project_id": pid, "file": "Model.xlsx", "based_on_version": 1, "reason": BOB_REASON,
                           "content_base64": b64(w.files.model_v2.read_bytes())})

    # Alice's AI catches up and fixes the deck and the write-up.
    alice.chat("get_project_context", {"project_id": pid})
    d = alice.chat("open_file", {"project_id": pid, "file": "Deck.pptx", "include_content": True})
    deck = base64.b64decode(d["content_base64"])
    deck = replace_in_pptx(deck, {"$420m": "$365m"}, only_slides={1})
    deck = replace_in_pptx(deck, {"$62": "$51"}, only_slides={2})
    alice.chat("save_file", {"project_id": pid, "file": "Deck.pptx", "based_on_version": d["version"],
                             "reason": "Deck now uses the new model's EBITDA and target.", "content_base64": b64(deck)})
    wd = alice.chat("open_file", {"project_id": pid, "file": "Writeup.docx", "include_content": True})
    doc = base64.b64decode(wd["content_base64"])
    doc = replace_in_docx(doc, {"$420,000,000": "$365,000,000"}, only_paras={2})
    doc = replace_in_docx(doc, {"$62": "$51"}, only_paras={3})
    alice.chat("save_file", {"project_id": pid, "file": "Writeup.docx", "based_on_version": wd["version"],
                             "reason": "Write-up now uses the new model's EBITDA and target.", "content_base64": b64(doc)})

    told_twice = _finish(alice, pid, app, steps)

    # The fixed end state: nothing left out of date, Bob's save agreed by Alice.
    assert open_places(app, pid) == []
    ctx = alice.chat("get_project_context", {"project_id": pid})
    model = next(f for f in ctx["files"] if f["name"] == "Model.xlsx")
    assert "Alice" in model["agreed_by"]
    assert not [i for i in ctx["items"] if i["kind"] == "open_item" and i["status"] == "open"]

    detail = steps.summary()
    score("w1_trips_out_of_chat", steps.trips_out_of_chat(), detail)
    score("w1_page_clicks", steps.count("page_click"), detail)
    score("w1_told_twice", told_twice, detail)


def test_w2_two_at_once(app, server, tmp_path, score):
    steps = Steps()
    w = sphere(app, server, tmp_path, steps, docs=False)
    pid, alice, bob = w.pid, w.alice, w.bob

    a = alice.chat("open_file", {"project_id": pid, "file": "Model.xlsx", "include_content": True})
    b = bob.chat("open_file", {"project_id": pid, "file": "Model.xlsx", "include_content": True})
    bob_edit = set_cells(base64.b64decode(b["content_base64"]), {"Assumptions!C5": 365})
    bob.chat("save_file", {"project_id": pid, "file": "Model.xlsx", "based_on_version": 1, "reason": BOB_REASON, "content_base64": b64(bob_edit)})

    alice_edit = set_cells(base64.b64decode(a["content_base64"]), {"Assumptions!C9": 1700})
    refused, latest = None, None
    try:
        alice.chat("save_file", {"project_id": pid, "file": "Model.xlsx", "based_on_version": 1,
                                 "reason": "Net debt now includes the new leases.", "content_base64": b64(alice_edit)})
    except ToolFailed as e:
        refused, latest = str(e), e.extra.get("latest")
    assert refused is not None, "Alice's save from the old version must be refused"

    # Alice's AI redoes its edit on the newest version, the way the refusal tells it to. If the
    # refusal handed the newer file back, it doesn't need to open it again.
    if latest is None:
        latest = alice.chat("open_file", {"project_id": pid, "file": "Model.xlsx", "include_content": True})
    merged = set_cells(base64.b64decode(latest["content_base64"]), {"Assumptions!C9": 1700})
    alice.chat("save_file", {"project_id": pid, "file": "Model.xlsx", "based_on_version": latest["version"],
                             "reason": "Net debt now includes the new leases.", "content_base64": b64(merged)})

    final = read_cells(current_bytes(app, pid, "Model.xlsx"), ["Assumptions!C5", "Assumptions!C9"])
    assert final == {"Assumptions!C5": 365, "Assumptions!C9": 1700}, "both changes must survive"
    score("w2_steps", len(steps.log), steps.summary() + [f"refusal: {refused}"])
