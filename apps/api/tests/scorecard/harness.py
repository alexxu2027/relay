"""Scorecard harness: people who act in chat (real MCP calls) or on the Relay page (real web
routes), with every action counted by where it happened."""

from __future__ import annotations

import asyncio
import base64
import html as html_mod
import io
import json
import re
import uuid
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from relay_api import accounts
from relay_api import services as svc


class ToolFailed(Exception):
    """A tool call was refused; the text is what the AI sees. extra: any data handed back with
    the refusal (for example the newer file when a save was refused)."""

    def __init__(self, text: str, extra: dict | None = None):
        super().__init__(text)
        self.extra = extra or {}


@dataclass
class Steps:
    log: list[tuple[str, str]] = field(default_factory=list)  # (who, "chat"|"page_visit"|"page_click", what)

    def add(self, who: str, where: str, what: str):
        self.log.append((who, where, what))

    def count(self, where: str) -> int:
        return sum(1 for _, w, _ in self.log if w == where)

    def trips_out_of_chat(self) -> int:
        """Times a person had to go to the Relay page (one per page visit)."""
        return self.count("page_visit")

    def summary(self) -> list[str]:
        return [f"{who} {where}: {what}" for who, where, what in self.log]


class Person:
    def __init__(self, app, server_url: str, name: str, steps: Steps):
        self.app, self.url, self.name, self.steps = app, server_url, name, steps
        self.email = f"{name.lower()}-{uuid.uuid4().hex[:6]}@example.com"
        self.password = "a long password"
        with app.state.transaction() as db:
            svc.signup(db, self.email, self.password, name)
        self.web = TestClient(app)
        page = self.web.get("/login")
        r = self.web.post("/login", data={"csrf": _csrf(page.text), "email": self.email, "password": self.password, "next": "/"}, follow_redirects=False)
        assert r.status_code == 303, r.text
        self.token: str | None = None
        self._page: str | None = None
        self._page_pid: str | None = None

    def actor(self, db) -> svc.Actor:
        raw, _ = accounts.login(db, self.email, self.password, 1)
        return svc.authenticate(db, raw, "web")

    def connect_ai(self, project_id: str):
        with self.app.state.transaction() as db:
            self.token, _ = svc.create_access_token(db, self.actor(db), project_id, f"{self.name}'s AI", True, 30)

    # ------------------------------------------------------------------ chat

    def chat(self, tool: str, args: dict | None = None) -> dict:
        """One tool call by this person's AI, counted as a chat step. Raises ToolFailed with the
        text the AI would see if Relay refuses."""
        self.steps.add(self.name, "chat", tool)
        res = call_tool(self.url, self.token, tool, args or {})
        if res.isError:
            extra = json.loads(res.content[1].text) if len(res.content) > 1 else {}
            raise ToolFailed(res.content[0].text, extra)
        return json.loads(res.content[0].text)

    def tools(self) -> set[str]:
        return set(call_tool(self.url, self.token, None))

    # ------------------------------------------------------------------ page

    def visit(self, project_id: str) -> str:
        """Open the project page (counted once per visit: a trip out of chat)."""
        self.steps.add(self.name, "page_visit", "open project page")
        r = self.web.get(f"/p/{project_id}")
        assert r.status_code == 200, r.text
        self._page, self._page_pid = r.text, project_id
        return r.text

    def look(self, project_id: str) -> str:
        """Read the page without counting a visit (for checks and for a page already open)."""
        r = self.web.get(f"/p/{project_id}")
        assert r.status_code == 200
        self._page, self._page_pid = r.text, project_id
        return r.text

    def navigate(self, href: str) -> str:
        """Follow a link on the page that is already open (counted as a click)."""
        self.steps.add(self.name, "page_click", "follow link")
        r = self.web.get(html_mod.unescape(href))
        assert r.status_code == 200, r.text
        self._page = r.text
        return r.text

    def click(self, action: str, data: dict | None = None) -> dict:
        """Submit one form on the page, counted as a click. Returns the message the person sees."""
        what = "agree" if action.endswith("/agree") else "tick a checklist place" if "/stale/" in action else action.rsplit("/", 1)[-1]
        self.steps.add(self.name, "page_click", what)
        csrf = _csrf(self._page) if self._page else ""
        r = self.web.post(action, data={"csrf": csrf, **(data or {})}, follow_redirects=False)
        assert r.status_code == 303, r.text
        q = parse_qs(urlparse(r.headers["location"]).query)
        return {"msg": (q.get("msg") or [""])[0], "err": (q.get("err") or [""])[0]}


def call_tool(url: str, token: str, tool: str | None, args: dict | None = None):
    async def go():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60) as http:
            async with streamable_http_client(f"{url}/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    if tool is None:
                        return [t.name for t in (await s.list_tools()).tools]
                    return await s.call_tool(tool, args or {})

    return asyncio.run(go())


def _csrf(page: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', page or "")
    return m.group(1) if m else ""


# ---------------------------------------------------------------------- the starting project


@dataclass
class Sphere:
    alice: Person
    bob: Person
    pid: str
    files: object  # relay_artifacts.synthetic.SyntheticProject


def sphere(app, server_url: str, tmp_path, steps: Steps, docs: bool = True) -> Sphere:
    """Alice's project: deck, write-up and model v1, uploaded by Alice herself (not counted).
    Bob is an editor. Both have their AI connected."""
    from relay_artifacts import synthetic

    files = synthetic.build(tmp_path / "syn")
    alice, bob = Person(app, server_url, "Alice", steps), Person(app, server_url, "Bob", steps)
    with app.state.transaction() as db:
        a = alice.actor(db)
        p = svc.create_project(db, a, "Sphere pitch (synthetic)")
        raw, _ = svc.create_invite(db, a, p.id, "editor", 1)
        svc.accept_invite(db, bob.actor(db), raw)
        pid = str(p.id)
        uploads = [("Model.xlsx", files.model_v1)] + ([("Deck.pptx", files.deck), ("Writeup.docx", files.writeup)] if docs else [])
        for name, path in uploads:
            r = svc.upload_version(db, app.state.storage, a, pid, name, path.read_bytes(), 0, None, 10**7)
            app.state.after_upload(db, a, pid, r)
    alice.connect_ai(pid)
    bob.connect_ai(pid)
    return Sphere(alice, bob, pid, files)


def open_places(app, pid: str) -> list[dict]:
    """Every unticked place on every open out-of-date checklist."""
    from sqlalchemy import select

    from relay_api.models import LogItem, Project

    out = []
    with app.state.transaction() as db:
        project = db.get(Project, svc._uuid(pid))
        for it in db.scalars(select(LogItem).where(LogItem.project_id == project.id, LogItem.kind == "open_item", LogItem.status == "open")).all():
            if not (it.source or {}).get("check"):
                continue
            done = set((it.source or {}).get("done") or [])
            out += [p | {"item_number": it.number} for p in svc.stale_places(db, project, it) if p["key"] not in done]
    return out


def current_bytes(app, pid: str, name: str, version: int | None = None) -> bytes:
    with app.state.transaction() as db:
        state = svc.get_state(db, _system_actor(db, pid), pid)
        f = next(f for f in state["files"] if f["name"] == name)
        _, ver = svc.get_version(db, _system_actor(db, pid), pid, f["artifact_id"], version)
        return app.state.storage.get(ver.storage_key)


def _system_actor(db, pid: str) -> svc.Actor:
    """The project's owner, for reading state in checks (never used to act)."""
    from sqlalchemy import select

    from relay_api.models import ProjectMember, User

    uid = db.scalar(select(ProjectMember.user_id).where(ProjectMember.project_id == svc._uuid(pid), ProjectMember.role == "owner"))
    from types import SimpleNamespace

    return svc.Actor(user=db.get(User, uid), via="web", token=SimpleNamespace(kind="session", project_id=None))


def still_says(app, pid: str, place: dict) -> bool:
    """Whether the current version of the place's document still contains the old text there."""
    import tempfile
    from pathlib import Path

    from relay_artifacts import extract_document

    data = current_bytes(app, pid, place["document"])
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / f"f{Path(place['document']).suffix}"
        p.write_bytes(data)
        blocks = {b.locator: b.text for b in extract_document(p)}
    return place["matched_text"] in blocks.get(place["locator"], "")


# ---------------------------------------------------------------------- page reading


def tick_forms(page: str) -> list[tuple[str, str]]:
    """(action, key) for every unticked place on the out-of-date checklist."""
    out = []
    for action, rest in re.findall(r'<form[^>]*action="(/p/[0-9a-f-]+/stale/[0-9a-f-]+)"[^>]*>(.*?)</form>', page, re.S):
        key = re.search(r'name="key" value="([^"]+)"', rest)
        if key and 'name="done" value="true"' in rest:
            out.append((action, html_mod.unescape(key.group(1))))
    return out


def agree_forms(page: str) -> list[str]:
    return sorted(set(re.findall(r'action="(/p/[0-9a-f-]+/files/[0-9a-f-]+/v/\d+/agree)"', page)))


def visible_text(page: str) -> str:
    """The words a person sees on the page: no scripts, styles, tags or attribute values."""
    t = re.sub(r"<(script|style|template)\b.*?</\1>", " ", page, flags=re.S | re.I)
    t = re.sub(r"<!--.*?-->", " ", t, flags=re.S)
    t = re.sub(r"<[^>]+>", "\n", t)
    t = html_mod.unescape(t)
    return "\n".join(line.strip() for line in t.splitlines() if line.strip())


# ---------------------------------------------------------------------- file edits (the "AI's" edits)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def replace_in_pptx(data: bytes, swaps: dict[str, str], only_slides: set[int] | None = None) -> bytes:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    for n, slide in enumerate(prs.slides, 1):
        if only_slides and n not in only_slides:
            continue
        frames = [s.text_frame for s in slide.shapes if s.has_text_frame]
        for s in slide.shapes:
            if s.has_table:
                frames += [c.text_frame for row in s.table.rows for c in row.cells]
        if slide.has_notes_slide:
            frames.append(slide.notes_slide.notes_text_frame)
        for tf in frames:
            for p in tf.paragraphs:
                for run in p.runs:
                    for old, new in swaps.items():
                        run.text = run.text.replace(old, new)
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def replace_in_docx(data: bytes, swaps: dict[str, str], only_paras: set[int] | None = None) -> bytes:
    from docx import Document

    d = Document(io.BytesIO(data))
    for n, p in enumerate(d.paragraphs, 1):
        if only_paras and n not in only_paras:
            continue
        for run in p.runs:
            for old, new in swaps.items():
                run.text = run.text.replace(old, new)
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def set_cells(data: bytes, values: dict[str, float]) -> bytes:
    """Edit input cells in a workbook (as an AI's code tool would). Formula results are not
    recalculated, the same as openpyxl in a sandbox."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data))
    for ref, value in values.items():
        sheet, cell = ref.split("!")
        wb[sheet][cell] = value
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def read_cells(data: bytes, refs: list[str]) -> dict[str, object]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data))
    return {ref: wb[ref.split("!")[0]][ref.split("!")[1]].value for ref in refs}
