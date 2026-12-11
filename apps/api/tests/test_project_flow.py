"""Files, project log, concurrency, idempotency, context brief, events (spec E02 to E05)."""

import hashlib
import threading

from sqlalchemy.orm import Session

from relay_api import services as svc


# ---------------------------------------------------------------- files


def test_versions_are_immutable_and_sequential(team):
    alice, bob, _, pid, _ = team
    r1 = alice.upload(pid, "Model.xlsx", b"version one", 0)
    assert r1.status_code == 201 and r1.json()["version"] == 1
    aid = r1.json()["artifact_id"]
    r2 = bob.upload(pid, "Model.xlsx", b"version two", 1, note="cut EBITDA")
    assert r2.status_code == 201 and r2.json()["version"] == 2 and r2.json()["uploaded_by"] == "Bob"
    assert alice.get(f"/v1/projects/{pid}/files/{aid}/content", params={"version": 1}).content == b"version one"
    assert alice.get(f"/v1/projects/{pid}/files/{aid}/content").content == b"version two"
    vers = alice.get(f"/v1/projects/{pid}/files/{aid}/versions").json()["versions"]
    assert [v["version"] for v in vers] == [2, 1]


def test_stale_upload_is_a_conflict_and_stores_nothing(team):
    """Both started from v1; Bob uploads first; Alice's upload must not overwrite."""
    alice, bob, _, pid, _ = team
    aid = alice.upload(pid, "Model.xlsx", b"v1", 0).json()["artifact_id"]
    assert bob.upload(pid, "Model.xlsx", b"bob v2", 1).status_code == 201
    r = alice.upload(pid, "Model.xlsx", b"alice v2", 1)
    assert r.status_code == 409
    assert r.json()["details"]["current_version"] == 2
    assert r.json()["details"]["uploaded_by"] == "Bob"
    assert alice.get(f"/v1/projects/{pid}/files/{aid}/content").content == b"bob v2"


def test_identical_upload_creates_no_new_version(team):
    alice, _, _, pid, _ = team
    alice.upload(pid, "Deck.pptx", b"same", 0)
    r = alice.upload(pid, "Deck.pptx", b"same", 1)
    assert r.status_code == 200 and r.json()["created"] is False and r.json()["version"] == 1


def test_upload_checks(team):
    alice, _, _, pid, _ = team
    assert alice.upload(pid, "a.txt", b"x", 0, sha256="0" * 64).status_code == 422
    good = hashlib.sha256(b"x").hexdigest()
    assert alice.upload(pid, "a.txt", b"x", 0, sha256=good).status_code == 201
    assert alice.upload(pid, "big.bin", b"x" * (1024 * 1024 + 1), 0).status_code == 413
    assert alice.upload(pid, "~$Model.xlsx", b"lock", 0).status_code == 422
    assert alice.upload(pid, "new.txt", b"x", 3).status_code == 409  # new file must start from 0
    r = alice.upload(pid, "../../etc/passwd", b"x", 0)
    assert r.status_code == 201 and r.json()["name"] == "passwd"  # path stripped, stored as a plain name


def test_non_ascii_file_names_download(team):
    """Regression (code review): names outside Latin-1 used to crash downloads with a 500."""
    from urllib.parse import quote

    import re as _re

    alice, _, _, pid, _ = team
    for name in ["Model – v2.xlsx", "Modèle financier.xlsx", "估值模型.xlsx", 'odd "quote".txt']:
        r = alice.upload(pid, name, f"bytes of {name}".encode(), 0)
        assert r.status_code == 201, r.text
        aid = r.json()["artifact_id"]
        d = alice.get(f"/v1/projects/{pid}/files/{aid}/content")
        assert d.status_code == 200 and d.content == f"bytes of {name}".encode()
        cd = d.headers["content-disposition"]
        stored = r.json()["name"]  # the HTTP client percent-encodes quote marks in multipart names
        assert f"filename*=UTF-8''{quote(stored, safe='')}" in cd
        assert _re.search(r'filename="[ -~]+"', cd)  # plain-ASCII fallback for old clients


def test_editing_claims(team):
    alice, bob, _, pid, _ = team
    aid = alice.upload(pid, "Model.xlsx", b"v1", 0).json()["artifact_id"]
    assert bob.post(f"/v1/projects/{pid}/files/{aid}/editing", json={}).json()["editing_by"] == "Bob"
    r = alice.post(f"/v1/projects/{pid}/files/{aid}/editing", json={})
    assert r.status_code == 409 and r.json()["details"]["editing_by"] == "Bob"
    state = alice.get(f"/v1/projects/{pid}/state").json()
    assert state["files"][0]["editing"]["by"] == "Bob"
    bob.upload(pid, "Model.xlsx", b"v2", 1)  # uploading releases the claim
    assert alice.get(f"/v1/projects/{pid}/state").json()["files"][0]["editing"] is None


# ---------------------------------------------------------------- log, review, context


def test_draft_review_and_context(team):
    """E02/E03: accepted items appear in context; drafts and rejected items don't unless asked."""
    alice, bob, _, pid, _ = team
    d = bob.post(f"/v1/projects/{pid}/log", json={"kind": "decision", "text": "Cut FY2027 base EBITDA to $365m", "reason": "lower utilization"}).json()
    rej = bob.post(f"/v1/projects/{pid}/log", json={"text": "Venue catalyst is near-term"}).json()
    assert d["status"] == "draft"
    assert alice.post(f"/v1/projects/{pid}/log/{d['id']}/review", json={"action": "accept", "expected_revision": 1}).status_code == 200
    assert alice.post(f"/v1/projects/{pid}/log/{rej['id']}/review", json={"action": "reject", "expected_revision": 1, "reason": "no date"}).status_code == 200
    bob.post(f"/v1/projects/{pid}/log", json={"text": "Provisional idea"})

    ctx = alice.get(f"/v1/projects/{pid}/context").json()
    brief = ctx["brief_markdown"]
    assert "Cut FY2027 base EBITDA to $365m" in brief and "lower utilization" in brief
    assert "Venue catalyst" not in brief
    # A teammate's draft shows only as something waiting on you, marked as a draft.
    assert [line for line in brief.splitlines() if "Provisional idea" in line] == ['- Waiting on you: draft finding #3 by Bob: "Provisional idea" (agree or decline).']
    assert f"Project revision {ctx['project_revision']}" in brief

    with_drafts = alice.get(f"/v1/projects/{pid}/context", params={"include_drafts": True}).json()["brief_markdown"]
    assert "[PROVISIONAL - not accepted] Provisional idea" in with_drafts
    assert "Venue catalyst" not in with_drafts  # rejected never included


def test_review_with_stale_revision_is_409(team):
    alice, bob, _, pid, _ = team
    it = bob.post(f"/v1/projects/{pid}/log", json={"text": "x"}).json()
    assert alice.post(f"/v1/projects/{pid}/log/{it['id']}/review", json={"action": "accept", "expected_revision": 1}).status_code == 200
    r = bob.post(f"/v1/projects/{pid}/log/{it['id']}/review", json={"action": "reject", "expected_revision": 1})
    assert r.status_code == 409 and r.json()["details"]["status"] == "accepted"


def test_concurrent_reviews_one_wins_one_conflicts(team, app):
    """E04: two people act on the same item revision at the same moment."""
    alice, bob, _, pid, _ = team
    it = bob.post(f"/v1/projects/{pid}/log", json={"text": "race"}).json()
    factory = app.state.session_factory
    results, barrier = [], threading.Barrier(2)

    def act(token, action):
        db: Session = factory()
        try:
            actor = svc.authenticate(db, token, "web")
            barrier.wait()
            svc.review_log_item(db, actor, pid, it["id"], action, 1)
            db.commit()
            results.append("ok")
        except svc.Conflict:
            db.rollback()
            results.append("conflict")
        finally:
            db.close()

    threads = [threading.Thread(target=act, args=(alice.token, "accept")), threading.Thread(target=act, args=(bob.token, "reject"))]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["conflict", "ok"]
    item = alice.get(f"/v1/projects/{pid}/log").json()["items"][0]
    assert item["item_revision"] == 2


def test_idempotent_retry_returns_same_item(team):
    """E05"""
    _, bob, _, pid, _ = team
    h = {"Idempotency-Key": "abc-123"}
    a = bob.post(f"/v1/projects/{pid}/log", json={"text": "once"}, headers=h)
    b = bob.post(f"/v1/projects/{pid}/log", json={"text": "once"}, headers=h)
    assert a.status_code == 201 and b.status_code == 200 and a.json()["id"] == b.json()["id"]
    assert len(bob.get(f"/v1/projects/{pid}/log").json()["items"]) == 1
    c = bob.post(f"/v1/projects/{pid}/log", json={"text": "different"}, headers=h)
    assert c.status_code == 422


def test_events_are_sequential_and_carry_no_contents(team):
    alice, bob, _, pid, _ = team
    bob.post(f"/v1/projects/{pid}/log", json={"text": "SECRET-NOTE-TEXT"})
    bob.upload(pid, "Model.xlsx", b"SECRET-BYTES", 0)
    ev = alice.get(f"/v1/projects/{pid}/events").json()
    seqs = [e["seq"] for e in ev["events"]]
    assert seqs == list(range(1, len(seqs) + 1))
    assert ev["project_revision"] == seqs[-1]
    assert "SECRET" not in str(ev)
    later = alice.get(f"/v1/projects/{pid}/events", params={"after_seq": seqs[-2]}).json()["events"]
    assert [e["seq"] for e in later] == [seqs[-1]]


def test_context_records_receipt(team, engine):
    from sqlalchemy import text

    alice, _, _, pid, _ = team
    rev = alice.get(f"/v1/projects/{pid}/context").json()["project_revision"]
    with engine.connect() as c:
        rows = c.execute(text("select via, revision from context_receipts")).all()
    assert rows == [("api", rev)]


def test_error_envelope_shape(team):
    alice, _, _, pid, _ = team
    r = alice.post(f"/v1/projects/{pid}/log", json={})
    body = r.json()
    assert r.status_code == 422 and set(body) == {"code", "message", "request_id", "details"}
    assert r.headers["X-Request-Id"] == body["request_id"]
