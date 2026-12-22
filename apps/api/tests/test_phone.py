"""What the phone layout relies on. The look itself is checked in a browser, not here."""

import re

from test_lifecycle import fid, pair  # noqa: F401
from test_workbench import files, sphere  # noqa: F401


def pane(page):
    return re.search(r'class="wb" data-pane="(\w+)"', page)[1]


def test_a_file_link_opens_on_the_file_and_the_project_on_the_session(pair):  # noqa: F811
    a, _, pid = pair
    page = a.get(f"/p/{pid}").text
    assert pane(page) == "main" and all(f'data-show="{p}"' in page for p in ("files", "main", "file"))
    assert pane(a.get(f"/p/{pid}?file={fid(a, pid, 'Deck.pptx')}").text) == "file"


def test_fields_do_not_make_phones_zoom_and_logins_can_be_filled_in(client):
    page = client.get("/login").text
    assert "font-size:16px !important" in page and 'autocomplete="current-password"' in page
    assert 'autocomplete="new-password"' in client.get("/signup").text


def test_the_pane_script_is_allowed_by_the_page_rules(pair):  # noqa: F811
    a, _, pid = pair
    r = a.get(f"/p/{pid}")
    nonce = re.search(r"'nonce-([^']+)'", r.headers["content-security-policy"])[1]
    assert all(n == nonce for n in re.findall(r'<script nonce="([^"]*)"', r.text)) and "<script>" not in r.text
