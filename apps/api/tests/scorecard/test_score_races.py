"""Scorecard goal 3: no unchecked overwriting when two people work at once.

Each race starts two people (or their AIs) from the same view of the project, then lets them
act one after the other, the way it happens in real life (minutes apart, not microseconds).
One race is truly simultaneous. For each race we record:
- lost: someone's work or intent was silently lost or overruled;
- told: the second person was told who changed what, so they can decide what to do.
"""

import base64
import threading

from scoring import score  # noqa: F401 (pytest fixture)
from harness import Steps, ToolFailed, b64, current_bytes, open_places, read_cells, set_cells, sphere, tick_forms

REASON = "Updated the model for the Q3 guidance cut."


def _items(person, pid):
    return person.chat("get_project_context", {"project_id": pid, "include_drafts": True})["items"]


def _mentions(text: str, *needles: str) -> bool:
    low = (text or "").lower()
    return all(n.lower() in low for n in needles)


def race_file_save(app, server, tmp_path):
    """Both AIs edit the model from v1; Bob saves first, then Alice."""
    w = sphere(app, server, tmp_path / "a", Steps(), docs=False)
    a = w.alice.chat("open_file", {"project_id": w.pid, "file": "Model.xlsx", "include_content": True})
    w.bob.chat("open_file", {"project_id": w.pid, "file": "Model.xlsx"})
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1, "reason": REASON,
                             "content_base64": b64(w.files.model_v2.read_bytes())})
    edit = set_cells(base64.b64decode(a["content_base64"]), {"Assumptions!C9": 1700})
    try:
        w.alice.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1, "reason": "Net debt update.", "content_base64": b64(edit)})
        return {"lost": True, "told": False, "note": "Alice's save from v1 went through over Bob's v2"}
    except ToolFailed as e:
        msg = str(e)
    final = read_cells(current_bytes(app, w.pid, "Model.xlsx"), ["Assumptions!C5"])
    return {"lost": final["Assumptions!C5"] != 365, "told": _mentions(msg, "Bob", "v2") and _mentions(msg, REASON[:20]),
            "note": f"AI sees: {msg}"}


def race_file_save_simultaneous(app, server, tmp_path):
    """Both AIs press save at the same instant, from the same version."""
    w = sphere(app, server, tmp_path / "b", Steps(), docs=False)
    data = {"Alice": set_cells(w.files.model_v1.read_bytes(), {"Assumptions!C9": 1700}), "Bob": w.files.model_v2.read_bytes()}
    out, gate = {}, threading.Barrier(2)

    def go(person):
        gate.wait()
        try:
            out[person.name] = person.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1,
                                                         "reason": f"{person.name}'s edit.", "content_base64": b64(data[person.name])})
        except ToolFailed as e:
            out[person.name] = str(e)

    threads = [threading.Thread(target=go, args=(p,)) for p in (w.alice, w.bob)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    saved = [n for n, r in out.items() if isinstance(r, dict) and r.get("saved")]
    refused = [r for r in out.values() if isinstance(r, str)]
    winner = saved[0] if saved else "?"
    return {"lost": len(saved) != 1 or len(refused) != 1, "told": bool(refused) and _mentions(refused[0], winner),
            "note": f"saved: {saved}; the other sees: {refused}"}


def race_accept_vs_decline(app, server, tmp_path):
    """Alice and Bob both have a draft decision on screen. Bob agrees; then Alice declines."""
    w = sphere(app, server, tmp_path / "c", Steps(), docs=False)
    w.alice.chat("publish_finding", {"project_id": w.pid, "text": "Use a 15x multiple.", "reason": "Peers trade at 14-16x.",
                                     "idempotency_key": "d1", "kind": "decision"})
    item = next(i for i in _items(w.alice, w.pid) if i["status"] == "draft")
    w.alice.visit(w.pid)
    w.bob.visit(w.pid)
    action = f"/p/{w.pid}/log/{item['id']}/review"
    assert not w.bob.click(action, {"action": "accept", "expected_revision": str(item["item_revision"])})["err"]
    seen = w.alice.click(action, {"action": "reject", "expected_revision": str(item["item_revision"])})
    now = next(i for i in _items(w.alice, w.pid) if i["number"] == item["number"])
    return {"lost": now["status"] != "accepted", "told": bool(seen["err"]) and _mentions(seen["err"], "Bob"),
            "note": f"Alice sees: {seen}"}


def race_tick_on_replaced_checklist(app, server, tmp_path):
    """Alice has the out-of-date checklist open. Bob's AI saves a newer model, which replaces that
    checklist with a new one. Alice then ticks a place on the list she has open."""
    w = sphere(app, server, tmp_path / "d", Steps())
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1, "reason": REASON,
                             "content_base64": b64(w.files.model_v2.read_bytes())})
    w.alice.visit(w.pid)
    import re

    href = re.findall(r'href="(/p/[^"]+tab=stale)"', w.alice.look(w.pid))[0]
    page = w.alice.navigate(href)
    action, key = tick_forms(page)[0]
    v3 = set_cells(current_bytes(app, w.pid, "Model.xlsx"), {"Assumptions!C5": 350})
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 2, "reason": "Cut again after the call.",
                             "content_base64": b64(v3)})
    seen = w.alice.click(action, {"key": key, "done": "true"})
    # Her tick should count on the list that is current now, or she should be told it didn't.
    still_open = any(p["key"] == key for p in open_places(app, w.pid))
    told = bool(seen["err"]) or _mentions(seen["msg"], "replaced")
    return {"lost": still_open and not told, "told": told, "note": f"Alice sees: {seen}; place still open on the new list: {still_open}"}


def race_agree_vs_newer_save(app, server, tmp_path):
    """Alice has Bob's AI save (v2) on screen with an Agree button. Bob's AI saves v3. Alice agrees."""
    w = sphere(app, server, tmp_path / "e", Steps(), docs=False)
    r2 = w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1, "reason": REASON,
                                  "content_base64": b64(w.files.model_v2.read_bytes())})
    w.alice.visit(w.pid)
    ctx = w.alice.chat("get_project_context", {"project_id": w.pid})
    aid = next(f["artifact_id"] for f in ctx["files"] if f["name"] == "Model.xlsx")
    v3 = set_cells(current_bytes(app, w.pid, "Model.xlsx"), {"Assumptions!C5": 350})
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": r2["version"], "reason": "Cut again after the call.",
                             "content_base64": b64(v3)})
    seen = w.alice.click(f"/p/{w.pid}/files/{aid}/v/2/agree")
    told = bool(seen["err"]) or _mentions(seen["msg"], "v3")
    return {"lost": False, "told": told, "note": f"Alice sees: {seen}"}


def race_replace_vs_accept(app, server, tmp_path):
    """Alice's AI drafts a decision (15x). Bob's AI saves a model that says it replaces that draft
    (14x). Alice, with the draft on screen, agrees with her draft anyway."""
    w = sphere(app, server, tmp_path / "f", Steps(), docs=False)
    w.alice.chat("publish_finding", {"project_id": w.pid, "text": "Use a 15x multiple.", "reason": "Peers trade at 14-16x.",
                                     "idempotency_key": "d2", "kind": "decision"})
    item = next(i for i in _items(w.alice, w.pid) if i["status"] == "draft")
    w.alice.visit(w.pid)
    edit = set_cells(w.files.model_v1.read_bytes(), {"Assumptions!C8": 14})
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1, "reason": "14x: the 15x peers were re-rated.",
                             "content_base64": b64(edit), "replaces": [item["number"]]})
    seen = w.alice.click(f"/p/{w.pid}/log/{item['id']}/review", {"action": "accept", "expected_revision": str(item["item_revision"])})
    told = bool(seen["err"]) or _mentions(seen["msg"], "Model.xlsx")
    return {"lost": not told, "told": told, "note": f"Alice sees: {seen}"}


def race_claim_editing(app, server, tmp_path):
    """Bob's AI says it is editing the model; then Alice's AI tries to start editing it too."""
    w = sphere(app, server, tmp_path / "g", Steps(), docs=False)
    w.bob.chat("claim_editing", {"project_id": w.pid, "file": "Model.xlsx"})
    try:
        w.alice.chat("claim_editing", {"project_id": w.pid, "file": "Model.xlsx"})
        return {"lost": True, "told": False, "note": "both hold the file"}
    except ToolFailed as e:
        return {"lost": False, "told": _mentions(str(e), "Bob"), "note": f"AI sees: {e}"}


def race_two_ticks(app, server, tmp_path):
    """Alice and Bob both have the checklist open and tick different places."""
    w = sphere(app, server, tmp_path / "h", Steps())
    w.bob.chat("save_file", {"project_id": w.pid, "file": "Model.xlsx", "based_on_version": 1, "reason": REASON,
                             "content_base64": b64(w.files.model_v2.read_bytes())})
    import re

    pages = {}
    for p in (w.alice, w.bob):
        p.visit(w.pid)
        pages[p.name] = p.navigate(re.findall(r'href="(/p/[^"]+tab=stale)"', p.look(w.pid))[0])
    (a_act, a_key), (b_act, b_key) = tick_forms(pages["Alice"])[0], tick_forms(pages["Bob"])[1]
    w.alice.click(a_act, {"key": a_key, "done": "true"})
    w.bob.click(b_act, {"key": b_key, "done": "true"})
    left = {p["key"] for p in open_places(app, w.pid)}
    return {"lost": a_key in left or b_key in left, "told": True, "note": "both ticks kept" if not (a_key in left or b_key in left) else "a tick was lost"}


RACES = [race_file_save, race_file_save_simultaneous, race_accept_vs_decline, race_tick_on_replaced_checklist,
         race_agree_vs_newer_save, race_replace_vs_accept, race_claim_editing, race_two_ticks]


def test_races(app, server, tmp_path, score):
    results = {r.__name__: r(app, server, tmp_path) for r in RACES}
    detail = [f"{name}: {'LOST' if r['lost'] else 'kept'}, {'told' if r['told'] else 'NOT TOLD'}. {r['note']}" for name, r in results.items()]
    score("races_lost", sum(1 for r in results.values() if r["lost"]), detail)
    score("races_unclear", sum(1 for r in results.values() if not r["told"]), detail)
