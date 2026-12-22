"""Pages must not get slower with every file, note and version a project gathers. Counting the
questions asked of the database is steady; timing isn't."""

from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from test_web import _project_id, _signup
from test_workbench import _post, _upload, files  # noqa: F401


@contextmanager
def counted(engine):
    seen = []

    def one(conn, cursor, statement, *rest):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", one)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", one)


def test_pages_ask_no_more_questions_as_a_project_grows(app, engine, files):  # noqa: F811
    c = TestClient(app)
    _signup(c, "gina")
    pid = _project_id(c)
    _upload(c, pid, "Deck.pptx", files.deck.read_bytes(), 0)
    v1, v2 = files.model_v1.read_bytes(), files.model_v2.read_bytes()
    for n in range(4):
        _upload(c, pid, "Model.xlsx", (v1, v2)[n % 2], n)
    _post(c, pid, "/question one?")

    def count():
        out = {}
        for q in ("", "?view=log", "?view=setup", "?tab=stale"):
            c.get(f"/p/{pid}{q}")
            with counted(engine) as seen:
                assert c.get(f"/p/{pid}{q}").status_code == 200
            out[q] = len(seen)
        with counted(engine) as seen:
            c.get(f"/p/{pid}/live")
        return out | {"live": len(seen)}

    small = count()
    for n in range(4, 10):
        _upload(c, pid, "Model.xlsx", (v1, v2)[n % 2], n)
    for n in range(6):
        _upload(c, pid, f"Notes {n}.md", f"note {n}".encode(), 0)
        _post(c, pid, f"/decision Use {n}x")
    big = count()
    for page in small:
        # A little room: the brief on the setup page looks closer at files that changed lately.
        assert big[page] <= small[page] + (12 if page == "?view=setup" else 2), (page, small, big)
    assert big["live"] <= 15


def test_a_full_reader_says_try_again(app, files, monkeypatch):  # noqa: F811
    from relay_api import reader

    c = TestClient(app)
    _signup(c, "gina")
    pid = _project_id(c)
    _upload(c, pid, "Deck.pptx", files.deck.read_bytes(), 0)
    monkeypatch.setattr(reader, "_mode", "process")
    monkeypatch.setattr(reader, "SECONDS", 0.05)
    taken = [reader._slots.acquire() for _ in range(reader.AT_ONCE)]
    try:
        page = c.get(f"/p/{pid}").text
        from test_web import _csrf

        r = c.post(f"/p/{pid}/files", data={"csrf": _csrf(page), "expected_version": "0"}, files={"file": ("Model.xlsx", files.model_v1.read_bytes())})
        assert r.status_code < 500 and "Try again in a minute" in r.text
        assert "Model.xlsx" not in c.get(f"/p/{pid}/live").text
        assert "Upload" in c.get(f"/p/{pid}").text  # the project itself still opens
    finally:
        for _ in taken:
            reader._slots.release()


def test_a_trickling_download_is_given_up_on(monkeypatch):
    import httpx

    from relay_api import attachments
    from relay_api.errors import Invalid

    monkeypatch.setattr(attachments, "TOTAL_SECONDS", -1)
    with pytest.raises(Invalid, match="too long"):
        attachments.fetch("https://files.openai.com/a", ("openai.com",), 100, httpx.MockTransport(lambda r: httpx.Response(200, content=b"x")))


def test_a_page_left_open_after_signing_out_can_tell(app):
    c = TestClient(app)
    _signup(c, "gina")
    pid = _project_id(c)
    assert "You've been signed out, so this page isn't updating" in c.get(f"/p/{pid}").text
    c.cookies.clear()
    assert c.get(f"/p/{pid}/live").status_code == 401
