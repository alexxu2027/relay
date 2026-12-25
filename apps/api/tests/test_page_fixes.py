"""Things people tripped over when three testers used the app (2026-12-24)."""

import io
import re

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from test_connector import ok
from test_lifecycle import fid
from test_pictures import CHART, TARGET, desk, model  # noqa: F401
from test_web import _csrf, _signup


@pytest.fixture
def page(app, desk):  # noqa: F811
    web = TestClient(app, headers={"accept": "text/html"})
    _signup(web, "clicker")
    path = f"/invite/{desk.alice.invite(desk.pid)}"
    web.post(path, data={"csrf": _csrf(web.get(path).text)})
    return web


def send(page, desk, name, data, **form):  # noqa: F811
    csrf = _csrf(page.get(f"/p/{desk.pid}").text)
    return page.post(f"/p/{desk.pid}/files", files={"file": (name, data)}, data={"csrf": csrf} | form).text


def test_a_new_version_can_have_another_file_name(page, desk):  # noqa: F811
    art = fid(page, desk.pid, "M.xlsx")
    assert "Uploaded Model FINAL (2).xlsx as M.xlsx v3." in send(page, desk, "Model FINAL (2).xlsx", model(85), expected_version="2", artifact_id=art)
    assert "can&#39;t be a new version of M.xlsx" in send(page, desk, "Notes.docx", b"x", expected_version="3", artifact_id=art)
    out = send(page, desk, "M.xlsx", model(99), expected_version="0")
    assert "there&#39;s already a M.xlsx here (v3)" in out and "Upload a new version" in out
    assert "after the v2 you started from" in send(page, desk, "x.xlsx", model(99), expected_version="2", artifact_id=art)  # still no silent overwrite


def test_you_cant_add_a_version_to_a_file_in_another_project(page, desk):  # noqa: F811
    other = desk.eve.new_project("Other")
    r = desk.eve.upload(other, "E.xlsx", model(1), 0).json()
    assert "Uploaded" not in send(page, desk, "E.xlsx", model(2), expected_version="1", artifact_id=r["artifact_id"])


def test_a_broken_spreadsheet_says_so_at_once(page, desk):  # noqa: F811
    assert "But Relay couldn&#39;t read what&#39;s in it" in send(page, desk, "Broken.xlsx", b"not a spreadsheet", expected_version="0")


def test_the_picture_is_shown_next_to_its_number(app, page, desk):  # noqa: F811
    ok(desk.read([TARGET]))
    art = fid(page, desk.pid, "W.docx")
    shown = page.get(f"/p/{desk.pid}?file={art}&tab=stale").text
    src = re.search(r'class="wb-shot"[^>]*src="([^"]+)"', shown)[1]
    r = page.get(src)
    assert r.content == CHART and r.headers["content-type"] == "image/png" and "sandbox" in r.headers["content-security-policy"]
    assert "the model now says $81" in shown
    assert page.get(f"/p/{desk.pid}/files/{art}/picture?at=nowhere").status_code == 404
    stranger = TestClient(app, headers={"accept": "text/html"})
    assert "Log in" in stranger.get(src).text
    _signup(stranger, "stranger")
    assert stranger.get(src).status_code == 404


def test_several_pictures_share_one_checklist(desk):  # noqa: F811
    ok(desk.read([TARGET]))
    ok(desk.read([{"text": "$77", "label": "Price target"}]))
    [item] = desk.lists()
    assert [p["place"] for p in item["open_places"]] == ["picture 1", "picture 2"]
    ok(desk.ai("mark_places_checked", item_number=item["number"], places=[p["key"] for p in item["open_places"]]))
    assert desk.lists() == []


def test_a_mistyped_command_is_recognised_and_kept(page, desk):  # noqa: F811
    text = page.get(f"/p/{desk.pid}").text
    out = page.post(f"/p/{desk.pid}/post", data={"csrf": _csrf(text), "text": "/decison Use 16x"}).text
    assert "Did you mean /decision?" in out and 'class="wb-compose" data-keep' in out


def test_a_file_that_is_too_big_gets_a_page_with_the_limit(page, desk):  # noqa: F811
    r = page.post(f"/p/{desk.pid}/files", content=b"x", headers={"content-length": str(10**9)})
    assert r.status_code == 413 and "takes files up to" in r.text and "<h1>" in r.text
    assert re.search(r'type="file" name="file" required data-max-mb="\d+"', page.get(f"/p/{desk.pid}").text)


def test_an_ai_that_only_read_a_picture_counts_as_connected(page, desk):  # noqa: F811
    assert "AI last active" not in page.get(f"/p/{desk.pid}").text
    ok(desk.read([TARGET]))
    assert "AI last active" in page.get(f"/p/{desk.pid}").text


def test_percentages_and_units_read_like_the_document(page, desk):  # noqa: F811
    def sheet(margin, ebitda):
        wb, out = Workbook(), io.BytesIO()
        wb.active.append(["($ in millions)", "FY2027"])
        wb.active.append(["Operating margin", margin])
        wb.active.append(["Adjusted EBITDA", ebitda])
        wb.active["B2"].number_format = "0.0%"
        wb.save(out)
        return out.getvalue()

    desk.alice.upload(desk.pid, "S.xlsx", sheet(0.093, 322), 0)
    desk.alice.upload(desk.pid, "S.xlsx", sheet(0.11, 306), 1)
    assert "9.3%" in page.get(f"/p/{desk.pid}").text and "9.3% to 11%" in str(ok(desk.ai("get_project_context")))
    out = ok(desk.read([{"text": "$322m", "label": "Adjusted EBITDA", "period": "FY2027"}]))
    assert [x["should_be"] for x in out["possible_old_numbers"]] == ["$306m"]
