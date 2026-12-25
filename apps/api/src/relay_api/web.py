"""Server-rendered pages for milestone 1 (ADR 0017). Cookie session plus CSRF token on every form."""

from __future__ import annotations

import difflib
import hmac
import secrets
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlparse, parse_qsl

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from relay_artifacts import in_picture

from . import accounts, guard, lifecycle, pictures, provenance, qr, readiness, totp
from . import services as svc
from . import workbench as wb
from .analysis import _short as analysis_place
from .api import CSRF_COOKIE, DB, SESSION_COOKIE
from .errors import AppError, Conflict, Invalid, NotFound, Unauthorized
from .models import ContextReceipt

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

SOURCE_LABELS = {
    "web": "on the web",
    "sync": "from the folder helper",
    "connector": "from an AI connector",
    "system": "by the automatic check",
    "api": "through the API",
}


def _when(iso: str | None, empty: str = "") -> Markup:
    """A readable time. The server only knows UTC, so it writes that, and a small script in
    base.html rewrites it into the viewer's own time zone. The ISO value stays in datetime=."""
    if not iso:
        return Markup(escape(empty))
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return Markup(escape(iso))
    text = f"{dt:%b} {dt.day}, {dt.year}, {dt:%H:%M} UTC"
    return Markup('<time datetime="{}">{}</time>').format(iso, text)


def _stamp(iso: str | None, fmt: str) -> Markup:
    """A <time> the page script shows as a local clock time ("time") or day ("day")."""
    if not iso:
        return Markup("")
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(timezone.utc)
    text = f"{dt:%H:%M} UTC" if fmt == "time" else f"{dt:%a} {dt:%b} {dt.day}"
    return Markup('<time datetime="{}" data-fmt="{}">{}</time>').format(iso, fmt, text)


def _source(via: str | None) -> str:
    return SOURCE_LABELS.get(via or "", f"via {via}" if via else "")


templates.env.filters["when"] = _when
templates.env.filters["source"] = _source
templates.env.filters["clock"] = lambda iso: _stamp(iso, "time")
templates.env.filters["day"] = lambda iso: _stamp(iso, "day")


def _csrf(request: Request) -> str:
    return request.cookies.get(CSRF_COOKIE) or request.state.__dict__.setdefault("new_csrf", secrets.token_urlsafe(24))


def _render(request: Request, name: str, ctx: dict, status: int = 200) -> HTMLResponse:
    csrf = _csrf(request)
    resp = templates.TemplateResponse(
        request,
        name,
        {"csrf": csrf, "msg": request.query_params.get("msg"), "err": request.query_params.get("err"), **ctx},
        status_code=status,
    )
    if not request.cookies.get(CSRF_COOKIE):
        resp.set_cookie(CSRF_COOKIE, csrf, httponly=True, samesite="lax", secure=request.app.state.settings.cookie_secure)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _check_csrf(request: Request, sent: str) -> None:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    if not cookie or not sent or not hmac.compare_digest(cookie.encode(), sent.encode()):
        raise Unauthorized("Your session form expired. Reload the page and try again.")


def _actor(request: Request, db: Session) -> svc.Actor | None:
    tok = request.cookies.get(SESSION_COOKIE)
    if not tok:
        return None
    try:
        a = svc.authenticate(db, tok, "web")
    except AppError:
        return None
    if a.token.kind != "session":
        return None
    request.state.user_id = str(a.user.id)  # for the request log
    return a


def _back(url: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    if msg:
        url += f"{sep}msg={quote(msg)}"
    elif err:
        url += f"{sep}err={quote(err)}"
    return RedirectResponse(url, status_code=303)


def _safe_next(nxt: str | None) -> str:
    return nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") and "\\" not in nxt else "/"


# ---------------------------------------------------------------- auth pages


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str | None = None):
    return _render(request, "auth.html", {"mode": "login", "next": _safe_next(next)})


@router.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request, next: str | None = None):
    return _render(request, "auth.html", {"mode": "signup", "next": _safe_next(next)})


LOGIN_COOKIE = "relay_login"  # between the password and the code


def _signed_in(request: Request, db: Session, user, nxt: str) -> Response:
    s = request.app.state.settings
    raw, _ = accounts.start_session(db, user, s.session_days)
    resp = RedirectResponse(_safe_next(nxt), status_code=303)
    resp.set_cookie(SESSION_COOKIE, raw, httponly=True, samesite="lax", secure=s.cookie_secure, max_age=s.session_days * 86400)
    resp.delete_cookie(LOGIN_COOKIE)
    return resp


def _after_password(request: Request, db: Session, user, nxt: str) -> Response:
    """The password was right. Is anything else needed before they're in?"""
    s = request.app.state.settings
    nxt = _safe_next(nxt)
    if user.confirm_email and request.app.state.mailer.on:  # with email off, nobody could confirm
        accounts.ask_to_confirm(db, request.app.state.mailer, s.base_url, user, nxt)
        return RedirectResponse(f"/confirm-email?next={quote(nxt)}", status_code=303)
    if user.two_step_since is None:
        return _signed_in(request, db, user, nxt)
    resp = RedirectResponse(f"/login/code?next={quote(nxt)}", status_code=303)
    resp.set_cookie(LOGIN_COOKIE, accounts.new_link(db, user, "login"), httponly=True, samesite="lax", secure=s.cookie_secure, max_age=600)
    return resp


@router.post("/login")
def login_post(request: Request, email: str = Form(...), password: str = Form(...), csrf: str = Form(""), next: str = Form("/"), db: Session = DB):
    try:
        _check_csrf(request, csrf)
        return _after_password(request, db, accounts.check_password(db, email, password, request.app.state.login_guard), next)
    except AppError as e:
        return _back(f"/login?next={quote(_safe_next(next))}", err=e.message)


@router.get("/login/code", response_class=HTMLResponse)
def code_page(request: Request, next: str | None = None):
    if not request.cookies.get(LOGIN_COOKIE):
        return RedirectResponse(f"/login?next={quote(_safe_next(next))}", status_code=303)
    return _render(request, "auth.html", {"mode": "code", "next": _safe_next(next)})


@router.post("/login/code")
def code_post(request: Request, code: str = Form(...), csrf: str = Form(""), next: str = Form("/"), db: Session = DB):
    back, raw = f"next={quote(_safe_next(next))}", request.cookies.get(LOGIN_COOKIE, "")
    try:
        _check_csrf(request, csrf)
        user = accounts.open_link(db, raw, "login")
    except AppError as e:
        return _back(f"/login?{back}", err=e.message)
    try:
        accounts.check_code(db, user, code, request.app.state.login_guard)
    except AppError as e:
        return _back(f"/login/code?{back}", err=e.message)
    accounts.open_link(db, raw, "login", use=True)
    return _signed_in(request, db, user, next)


@router.get("/forgot", response_class=HTMLResponse)
def forgot_page(request: Request):
    return _render(request, "auth.html", {"mode": "forgot", "next": "/", "mail_on": request.app.state.mailer.on})


@router.post("/forgot")
def forgot_post(request: Request, email: str = Form(...), csrf: str = Form("")):
    st = request.app.state
    try:
        _check_csrf(request, csrf)
    except AppError as e:
        return _back("/forgot", err=e.message)
    if not st.mailer.on:
        return RedirectResponse("/forgot", status_code=303)
    accounts.mail_reset(st.transaction, st.mailer, st.settings.base_url, email)
    return _render(request, "auth.html", {"mode": "forgot_sent"})  # the same whether or not there is an account


@router.get("/reset", response_class=HTMLResponse)
def reset_page(request: Request, t: str = "", db: Session = DB):
    try:
        accounts.open_link(db, t, "reset")
    except AppError as e:
        return _render(request, "error.html", {"user": None, "message": e.message}, status=e.status)
    return _render(request, "auth.html", {"mode": "reset", "next": "/", "t": t})


@router.post("/reset")
def reset_post(request: Request, t: str = Form(...), password: str = Form(...), csrf: str = Form(""), db: Session = DB):
    st = request.app.state
    try:
        _check_csrf(request, csrf)
        accounts.reset_password(db, t, password, st.mailer, st.login_guard)
    except AppError as e:
        db.rollback()
        return _back(f"/reset?t={quote(t)}", err=e.message)
    resp = _back("/login", msg="Your new password is saved. Log in with it.")
    resp.delete_cookie(SESSION_COOKIE)
    return resp


@router.get("/confirm-email", response_class=HTMLResponse)
def confirm_page(request: Request, t: str = "", next: str | None = None, db: Session = DB):
    """Opening the link isn't enough: mail programs open links too, to check them for viruses."""
    if not t:
        return _render(request, "auth.html", {"mode": "confirm_sent", "next": _safe_next(next)})
    try:
        accounts.open_link(db, t, "confirm")
    except AppError as e:
        return _render(request, "error.html", {"user": None, "message": e.message}, status=e.status)
    return _render(request, "auth.html", {"mode": "confirm", "next": _safe_next(next), "t": t})


@router.post("/confirm-email")
def confirm_post(request: Request, t: str = Form(...), csrf: str = Form(""), next: str = Form("/"), db: Session = DB):
    try:
        _check_csrf(request, csrf)
        accounts.confirm_email(db, t)
    except AppError as e:
        return _back("/login", err=e.message)
    return _back(f"/login?next={quote(_safe_next(next))}", msg="Thanks, your email is confirmed. Now log in.")


# ---------------------------------------------------------------- your account


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request, db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login?next=/account", status_code=303)
    return _render(request, "account.html", {"user": actor.user, "codes_left": len(actor.user.recovery_codes or [])})


@router.get("/account/two-step", response_class=HTMLResponse)
def two_step_page(request: Request, db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login?next=/account", status_code=303)
    u = actor.user
    if u.two_step_since is not None or not u.totp_secret:
        return RedirectResponse("/account", status_code=303)  # once it's on, the key is never shown again
    uri = totp.uri(u.totp_secret, u.email)
    spaced = " ".join(u.totp_secret[i:i + 4] for i in range(0, len(u.totp_secret), 4))
    return _render(request, "account.html", {"user": u, "setup": True, "qr": qr.svg(uri), "uri": uri, "secret": spaced})


def _account(request: Request, db: Session, csrf: str, work, err_to: str = "/account") -> Response:
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login?next=/account", status_code=303)
    try:
        _check_csrf(request, csrf)
        out = work(actor, request.app.state.login_guard)
    except AppError as e:
        db.rollback()
        return _back(err_to, err=e.message)
    if isinstance(out, list):  # recovery codes, shown this once
        return _render(request, "account.html", {"user": actor.user, "codes": out})
    return out


@router.post("/account/two-step/start")
def two_step_start(request: Request, password: str = Form(...), csrf: str = Form(""), db: Session = DB):
    def work(actor, g):
        accounts.begin_two_step(db, actor, password, g)
        return RedirectResponse("/account/two-step", status_code=303)

    return _account(request, db, csrf, work)


@router.post("/account/two-step/finish")
def two_step_finish(request: Request, code: str = Form(...), csrf: str = Form(""), db: Session = DB):
    return _account(request, db, csrf, lambda actor, g: accounts.finish_two_step(db, actor, code, g), "/account/two-step")


@router.post("/account/two-step/codes")
def two_step_codes(request: Request, password: str = Form(...), code: str = Form(...), csrf: str = Form(""), db: Session = DB):
    return _account(request, db, csrf, lambda actor, g: accounts.replace_codes(db, actor, password, code, g))


@router.post("/account/two-step/off")
def two_step_off(request: Request, password: str = Form(...), code: str = Form(...), csrf: str = Form(""), db: Session = DB):
    def work(actor, g):
        accounts.turn_off_two_step(db, actor, password, code, request.app.state.mailer, g)
        return _back("/account", msg="Two-step sign-in is off.")

    return _account(request, db, csrf, work)


@router.post("/account/password")
def password_change(request: Request, password: str = Form(...), new_password: str = Form(...), csrf: str = Form(""), db: Session = DB):
    def work(actor, g):
        accounts.change_password(db, actor, password, new_password, request.app.state.mailer, g)
        return _back("/account", msg="Your new password is saved. Other devices are signed out.")

    return _account(request, db, csrf, work)


@router.post("/signup")
def signup_post(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    display_name: str = Form(...),
    csrf: str = Form(""),
    next: str = Form("/"),
    db: Session = DB,
):
    try:
        _check_csrf(request, csrf)
        if request.app.state.settings.signup == "invite":
            # An invite page sends people here with next=/invite/<token>.
            kind, _, token = _safe_next(next).lstrip("/").partition("/")
            svc.check_signup_allowed(db, token if kind in ("invite", "workspace-invite") else None)
        user = svc.signup(db, email, password, display_name)
        accounts.ask_to_confirm(db, request.app.state.mailer, request.app.state.settings.base_url, user, _safe_next(next))
        if user.confirm_email:
            return RedirectResponse(f"/confirm-email?next={quote(_safe_next(next))}", status_code=303)
        return _signed_in(request, db, user, next)
    except AppError as e:
        db.rollback()
        return _back(f"/signup?next={quote(_safe_next(next))}", err=e.message)


@router.post("/logout")
def logout_post(request: Request, csrf: str = Form(""), db: Session = DB):
    actor = _actor(request, db)
    if actor is not None and hmac.compare_digest(request.cookies.get(CSRF_COOKIE, "").encode(), csrf.encode()):
        svc.logout(db, actor)
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# ---------------------------------------------------------------- projects


@router.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    return _render(
        request,
        "home.html",
        {
            "user": actor.user,
            "projects": svc.list_projects(db, actor),
            "trash": [p for p in svc.list_projects(db, actor, deleted=True) if p["role"] == "owner"],
            "trash_days": lifecycle.TRASH_DAYS,
            "workspaces": svc.list_workspaces(db, actor),
        },
    )


@router.post("/projects")
def create_project(request: Request, name: str = Form(...), workspace_id: str = Form(""), csrf: str = Form(""), db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        p = svc.create_project(db, actor, name, request.app.state.settings.max_projects_per_user, workspace_id or None)
        return _back(f"/p/{p.id}", msg="Project created.")
    except AppError as e:
        db.rollback()
        return _back("/", err=e.message)


VIEWS = ("session", "log", "setup")


def _project_page(request: Request, db: Session, actor: svc.Actor, project_id: str, extra: dict | None = None):
    """The Workbench: navigation on the left, one of three views in the middle (the shared
    session, the log, setup), and the selected file on the right."""
    extra = dict(extra or {})
    q = request.query_params
    view = extra.pop("view", None) or (q.get("view") if q.get("view") in VIEWS else "session")
    state = svc.get_state(db, actor, project_id)
    nav = wb.navigation(db, actor, project_id)
    ctx = {
        "user": actor.user,
        "state": state,
        "nav": nav,
        "view": view,
        "can_write": state["your_role"] in ("owner", "editor") and not state["archived"],
        "is_owner": state["your_role"] == "owner",
        "base_url": request.app.state.settings.base_url,
        "max_mb": request.app.state.settings.max_upload_bytes // (1024 * 1024),
        "inspector": wb.inspector(db, actor, project_id, q.get("file"), q.get("tab", "changes")),
    }
    if view == "session":
        ctx["timeline"] = wb.timeline(db, actor, project_id)
    elif view == "log":
        ctx["items"] = svc.list_log(db, actor, project_id)
    else:
        addable = []
        if state["your_role"] == "owner":
            try:
                in_project = {m["user_id"] for m in state["members"]}
                addable = [m for m in svc.get_workspace(db, actor, state["workspace_id"])["members"] if m["user_id"] not in in_project]
            except AppError:
                addable = []  # a guest owner who isn't in the workspace can still use invite links
        ctx |= {
            "brief": guard.protect(svc.get_context(db, actor, project_id, include_drafts=False))["brief_markdown"],
            "tokens": svc.list_access_tokens(db, actor, project_id),
            "receipts": svc.last_receipts(db, actor, project_id),
            "addable": addable,
            "aside": lifecycle.set_aside(db, actor, project_id),
            "trash_days": lifecycle.TRASH_DAYS,
        }
    return _render(request, "project.html", ctx | _numbers(request, db, actor, project_id, ctx["inspector"], q.get("n"), q.get("show")) | extra)


def _numbers(request: Request, db: Session, actor: svc.Actor, project_id: str, insp: dict | None, picked: str | None, show: str | None) -> dict:
    """The Numbers tab: every number in the open document, and the details of the picked one."""
    if not insp or insp["tab"] != "numbers":
        return {}
    project, _ = svc._membership(db, actor, project_id, "read")
    art = svc._artifact(db, project, insp["file"]["artifact_id"])
    try:
        traced = provenance.trace(db, request.app.state.storage, project, art)
    except AppError as e:
        return {"numbers_error": e.message}
    rows = sorted(traced["numbers"], key=lambda t: provenance.ORDER[t.status])
    one = next((t for t in rows if t.id == picked), None)
    n = provenance.counts(traced)
    if show not in n:  # open on what needs a look first
        show = one.status if one else next((s for s in provenance.ORDER if n[s]), "old")
    return {
        "numbers": traced | {
            "numbers": [{"id": t.id, "text": t.text, "place": analysis_place(t.locator), "status": t.status} for t in rows if t.status == show],
            "counts": n,
            "show": show,
            "picked": provenance.describe(db, project, art, one) if one else None,
        }
    }


def _return_to(request: Request, project_id: str) -> str:
    """After a form on the project page, go back to the view, file and tab the person was on."""
    ref = urlparse(request.headers.get("referer", ""))
    base = f"/p/{project_id}"
    if ref.path in (f"{base}/invite", f"{base}/tokens"):  # the page showing a new link or token
        return f"{base}?view=setup"
    if ref.path == base and (not ref.netloc or ref.netloc == request.url.netloc):
        q = [(k, v) for k, v in parse_qsl(ref.query) if k in ("view", "file", "tab", "n", "show")]
        return base + (f"?{urlencode(q)}" if q else "")
    return base


@router.get("/p/{project_id}", response_class=HTMLResponse)
def project_page(project_id: str, request: Request, db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse(f"/login?next=/p/{quote(project_id)}", status_code=303)
    try:
        return _project_page(request, db, actor, project_id)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=e.status)


def _post(request: Request, db: Session, project_id: str, csrf: str, fn, ok: str):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        result = fn(actor)
        if isinstance(result, Response):
            return result
        if isinstance(result, dict) and result.get("message"):
            ok = result["message"]  # something the person should know, not just "Saved."
        return _back(_return_to(request, project_id), msg=ok)
    except AppError as e:
        db.rollback()
        return _back(_return_to(request, project_id), err=e.message)


@router.post("/p/{project_id}/files")
def upload_file(
    project_id: str,
    request: Request,
    file: UploadFile = File(...),
    expected_version: int = Form(0),
    artifact_id: str = Form(""),  # "Upload a new version" of this file, whatever yours is called
    note: str = Form(""),
    csrf: str = Form(""),
    db: Session = DB,
):
    s = request.app.state.settings

    def do(actor):
        data = file.file.read(s.max_upload_bytes + 1)
        given = name = file.filename or ""
        if artifact_id:
            project, _ = svc._membership(db, actor, project_id, "write")
            name = svc._artifact(db, project, artifact_id).name
            kind = Path(name).suffix.lower()
            if Path(given).suffix.lower() != kind:
                raise Invalid(f"Nothing was saved: {given} can't be a new version of {name}, which is a {kind or 'different kind of'} file. To add it as its own file, use + Add a file.")
        try:
            r = svc.upload_version(db, request.app.state.storage, actor, project_id, name, data, expected_version, None, s.max_upload_bytes, note, s.project_quota_bytes)
        except Conflict as e:
            if not artifact_id and expected_version == 0 and (e.details or {}).get("current_version"):
                raise Conflict(f"Nothing was saved: there's already a {name} here (v{e.details['current_version']}). If yours is a newer copy, pick {name} in the file list and use Upload a new version.") from e
            raise
        hook = request.app.state.after_upload
        checked = hook(db, actor, project_id, r) if hook is not None and r["created"] else {}
        if not r["created"]:
            return _back(_return_to(request, project_id), msg=f"{r['name']} is identical to v{r['version']}; nothing new stored.")
        # Show the file just uploaded, in the view the person was on.
        view = dict(parse_qsl(urlparse(_return_to(request, project_id)).query)).get("view")
        shown = urlencode(({"view": view} if view else {}) | {"file": r["artifact_id"]})
        said = f"Uploaded {r['name']} v{r['version']}."
        if name.lower() != given.lower():
            said = f"Uploaded {given} as {r['name']} v{r['version']}."
        if checked.get("analysis_status") == "failed":
            return _back(f"/p/{project_id}?{shown}", msg=said + " But Relay couldn't read what's in it, so its numbers aren't checked. Does it open on your computer?")
        return _back(f"/p/{project_id}?{shown}", msg=said)

    return _post(request, db, project_id, csrf, do, "")


@router.get("/p/{project_id}/files/{artifact_id}/download")
def download(project_id: str, artifact_id: str, request: Request, version: int | None = None, db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        art, ver = svc.get_version(db, actor, project_id, artifact_id, version, archived_ok=True)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=e.status)
    return Response(
        request.app.state.storage.get(ver.storage_key),
        media_type="application/octet-stream",
        headers={"Content-Disposition": svc.content_disposition(f"v{ver.version}_{art.name}")},
    )


@router.get("/p/{project_id}/files/{artifact_id}/picture")
def picture(project_id: str, artifact_id: str, request: Request, at: str = "", db: Session = DB):
    """A picture in the current version of a document, for the person who has to look at it."""
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    storage = request.app.state.storage
    art, ver = svc.get_version(db, actor, project_id, artifact_id, None)
    p = next((p for p in pictures.in_version(storage, art, ver) if p.locator == at or in_picture(at, p.locator)), None)
    if p is None:
        raise NotFound("That picture isn't in the current version.")
    return Response(pictures.data(storage, art, ver, p), media_type=p.kind, headers={"Cache-Control": "private, max-age=60", "Content-Security-Policy": "default-src 'none'; sandbox"})


@router.post("/p/{project_id}/log")
def add_note(
    project_id: str,
    request: Request,
    kind: str = Form("finding"),
    text: str = Form(...),
    reason: str = Form(""),
    accept_now: bool = Form(False),
    csrf: str = Form(""),
    db: Session = DB,
):
    return _post(request, db, project_id, csrf, lambda a: svc.add_log_item(db, a, project_id, kind, text, reason, None, None, accept_now), "Added to the project log.")


COMMANDS = {"/decision": "decision", "/question": "open_item", "/finding": "finding"}


@router.post("/p/{project_id}/post")
def post_to_session(
    project_id: str, request: Request, text: str = Form(""), csrf: str = Form(""),
    about_file: str = Form(""), about_version: int = Form(0), db: Session = DB,
):
    """The note box under the session. Plain text is a note everyone (and every AI) sees.
    "/decision ..." proposes a decision, "/question ..." opens a question, "/finding ..." drafts a finding.
    With about_file and about_version (the Discuss box on a saved version), the note is about that version."""
    raw = (text or "").strip()
    if about_file:
        def discuss(a):
            project, _ = svc._membership(db, a, project_id, "read")
            return svc.add_log_item(db, a, project_id, "note", raw, "", svc.version_about(db, project, about_file, about_version))
        return _post(request, db, project_id, csrf, discuss, "Posted to the discussion.")
    cmd, _, rest = raw.partition(" ")
    kind = COMMANDS.get(cmd.lower())
    if kind is None and raw.startswith("/"):
        close = difflib.get_close_matches(cmd.lower(), COMMANDS, 1)
        unknown = f"Unknown command {cmd[:30]}. " + (f"Did you mean {close[0]}?" if close else "Try /decision, /question or /finding, or just write a note.")
        return _post(request, db, project_id, csrf, lambda a: _back(_return_to(request, project_id), err=unknown), "")
    body = rest.strip() if kind else raw
    done = {"decision": "Decision proposed. It waits for someone to agree.", "open_item": "Question added.", "finding": "Finding drafted for review."}.get(kind, "Note posted.")
    return _post(request, db, project_id, csrf, lambda a: svc.add_log_item(db, a, project_id, kind or "note", body), done)


@router.post("/p/{project_id}/files/{artifact_id}/v/{version}/agree")
def agree(project_id: str, artifact_id: str, version: int, request: Request, csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: svc.agree_version(db, a, project_id, artifact_id, version), "Agreed.")


@router.post("/p/{project_id}/stale/{item_id}")
def tick_stale(project_id: str, item_id: str, request: Request, key: str = Form(...), done: bool = Form(False), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: svc.tick_stale_place(db, a, project_id, item_id, key, done), "Saved.")


@router.get("/p/{project_id}/live")
def live(project_id: str, request: Request, db: Session = DB):
    """Polled by the Workbench every few seconds; the page refreshes its panes when this changes."""
    actor = _actor(request, db)
    if actor is None:
        return Response(status_code=401)
    try:
        state = svc.get_state(db, actor, project_id)
    except AppError as e:
        return Response(status_code=e.status)
    claims = ",".join(sorted(f"{f['name']}:{f['editing']['by']}" for f in state["files"] if f["editing"]))
    receipts = db.scalar(select(func.count()).select_from(ContextReceipt).where(ContextReceipt.project_id == svc._uuid(project_id), ContextReceipt.via == "connector"))
    return {"stamp": f"{state['revision']}|{receipts}|{claims}"}


@router.post("/p/{project_id}/log/{item_id}/review")
def review(
    project_id: str,
    item_id: str,
    request: Request,
    action: str = Form(...),
    expected_revision: int = Form(...),
    reason: str = Form(""),
    csrf: str = Form(""),
    db: Session = DB,
):
    return _post(request, db, project_id, csrf, lambda a: svc.review_log_item(db, a, project_id, item_id, action, expected_revision, reason), "Saved.")


@router.post("/p/{project_id}/editing/{artifact_id}")
def editing(project_id: str, artifact_id: str, request: Request, release: bool = Form(False), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: svc.claim_editing(db, a, project_id, artifact_id, release), "Saved.")


@router.get("/p/{project_id}/invite")
@router.get("/p/{project_id}/tokens")
def back_to_setup(project_id: str):
    """The page that shows a new link or token lives at the form's address. Opening that address
    again (from the address bar or history) goes to the setup view instead of "Not found"."""
    return RedirectResponse(f"/p/{quote(project_id)}?view=setup", status_code=303)


@router.post("/p/{project_id}/invite")
def invite(project_id: str, request: Request, role: str = Form("editor"), csrf: str = Form(""), db: Session = DB):
    s = request.app.state.settings

    def do(actor):
        raw, inv = svc.create_invite(db, actor, project_id, role, s.invite_hours)
        return _project_page(request, db, actor, project_id, {"view": "setup", "new_invite": f"{s.base_url}/invite/{raw}", "invite_hours": s.invite_hours})

    return _post(request, db, project_id, csrf, do, "")


@router.post("/p/{project_id}/tokens")
def new_token(
    project_id: str,
    request: Request,
    name: str = Form("AI connector"),
    can_write: bool = Form(False),
    csrf: str = Form(""),
    db: Session = DB,
):
    s = request.app.state.settings

    def do(actor):
        raw, _ = svc.create_access_token(db, actor, project_id, name, can_write, s.access_token_days)
        return _project_page(request, db, actor, project_id, {"view": "setup", "new_token": raw})

    return _post(request, db, project_id, csrf, do, "")


@router.post("/p/{project_id}/tokens/{token_id}/revoke")
def revoke_token(project_id: str, token_id: str, request: Request, csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: svc.revoke_access_token(db, a, token_id), "Token revoked.")


@router.post("/p/{project_id}/members/add")
def add_member(project_id: str, request: Request, user_id: str = Form(...), role: str = Form("editor"), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: svc.add_project_member(db, a, project_id, user_id, role), "Member added.")


@router.post("/p/{project_id}/members/{user_id}/role")
def member_role(project_id: str, user_id: str, request: Request, role: str = Form(...), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: svc.change_project_role(db, a, project_id, user_id, role), "Role changed.")


@router.post("/p/{project_id}/members/{user_id}/remove")
def member_remove(project_id: str, user_id: str, request: Request, csrf: str = Form(""), db: Session = DB):
    def do(actor):
        svc.remove_project_member(db, actor, project_id, user_id)
        if user_id == str(actor.user.id):
            return _back("/", msg="You left the project.")
        return None

    return _post(request, db, project_id, csrf, do, "Member removed.")


# ---------------------------------------------------------------- rename, archive, delete


@router.post("/p/{project_id}/rename")
def project_rename(project_id: str, request: Request, name: str = Form(""), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: lifecycle.rename_project(db, a, project_id, name), "Renamed.")


@router.post("/p/{project_id}/archive")
def project_archive(project_id: str, request: Request, archived: bool = Form(True), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: lifecycle.archive_project(db, a, project_id, archived), "Saved.")


@router.post("/p/{project_id}/delete")
def project_delete(project_id: str, request: Request, name: str = Form(""), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: _back("/", msg=lifecycle.delete_project(db, a, project_id, name)["message"]), "")


@router.post("/p/{project_id}/restore")
def project_restore(project_id: str, request: Request, csrf: str = Form(""), db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        return _back(f"/p/{quote(project_id)}", msg=lifecycle.restore_project(db, actor, project_id)["message"])
    except AppError as e:
        db.rollback()
        return _back("/", err=e.message)


@router.post("/p/{project_id}/files/{artifact_id}/rename")
def file_rename(project_id: str, artifact_id: str, request: Request, name: str = Form(""), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: lifecycle.rename_file(db, a, project_id, artifact_id, name), "Renamed.")


@router.post("/p/{project_id}/files/{artifact_id}/archive")
def file_archive(project_id: str, artifact_id: str, request: Request, csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: lifecycle.archive_file(db, a, project_id, artifact_id), "Archived.")


@router.post("/p/{project_id}/files/{artifact_id}/delete")
def file_delete(project_id: str, artifact_id: str, request: Request, name: str = Form(""), csrf: str = Form(""), db: Session = DB):
    return _post(request, db, project_id, csrf, lambda a: lifecycle.delete_file(db, a, project_id, artifact_id, name), "Deleted.")


@router.post("/p/{project_id}/files/{artifact_id}/restore")
def file_restore(project_id: str, artifact_id: str, request: Request, csrf: str = Form(""), db: Session = DB):
    hook = request.app.state.after_upload
    return _post(request, db, project_id, csrf, lambda a: lifecycle.restore_file(db, a, project_id, artifact_id, hook), "Restored.")


@router.post("/p/{project_id}/files/{artifact_id}/ready")
def ready_check(project_id: str, artifact_id: str, request: Request, csrf: str = Form(""), db: Session = DB):
    def do(actor):
        readiness.run(db, request.app.state.storage, actor, project_id, artifact_id)
        view = dict(parse_qsl(urlparse(_return_to(request, project_id)).query)).get("view")
        return RedirectResponse(f"/p/{project_id}?" + urlencode(({"view": view} if view else {}) | {"file": artifact_id, "tab": "ready"}), status_code=303)

    return _post(request, db, project_id, csrf, do, "")


@router.post("/p/{project_id}/files/{artifact_id}/source")
def number_source(
    project_id: str, artifact_id: str, request: Request, number: str = Form(""), choice: str = Form(""), model: str = Form(""), cell: str = Form(""),
    csrf: str = Form(""), db: Session = DB,
):
    st = request.app.state.storage
    return _post(request, db, project_id, csrf, lambda a: provenance.confirm(db, st, a, project_id, artifact_id, number, choice, model, cell), "Saved.")


# ---------------------------------------------------------------- workspaces (S6)


def _ws_post(request: Request, db: Session, workspace_id: str, csrf: str, fn, ok: str):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        result = fn(actor)
        if isinstance(result, Response):
            return result
        return _back(f"/w/{workspace_id}", msg=ok)
    except AppError as e:
        db.rollback()
        return _back(f"/w/{quote(workspace_id)}" if e.status != 404 else "/", err=e.message)


def _workspace_page(request: Request, db: Session, actor: svc.Actor, workspace_id: str, extra: dict | None = None):
    ws = svc.get_workspace(db, actor, workspace_id)
    return _render(request, "workspace.html", {"user": actor.user, "ws": ws, "invite_hours": request.app.state.settings.invite_hours, **(extra or {})})


@router.get("/w/{workspace_id}", response_class=HTMLResponse)
def workspace_page(workspace_id: str, request: Request, db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse(f"/login?next=/w/{quote(workspace_id)}", status_code=303)
    try:
        return _workspace_page(request, db, actor, workspace_id)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=e.status)


@router.post("/workspaces")
def workspace_create(request: Request, name: str = Form(...), csrf: str = Form(""), db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        ws = svc.create_workspace(db, actor, name)
        return _back(f"/w/{ws.id}", msg="Workspace created.")
    except AppError as e:
        db.rollback()
        return _back("/", err=e.message)


@router.post("/w/{workspace_id}/rename")
def workspace_rename(workspace_id: str, request: Request, name: str = Form(...), csrf: str = Form(""), db: Session = DB):
    return _ws_post(request, db, workspace_id, csrf, lambda a: svc.rename_workspace(db, a, workspace_id, name), "Renamed.")


@router.post("/w/{workspace_id}/invite")
def workspace_invite(workspace_id: str, request: Request, role: str = Form("member"), csrf: str = Form(""), db: Session = DB):
    s = request.app.state.settings

    def do(actor):
        raw, _ = svc.create_workspace_invite(db, actor, workspace_id, role, s.invite_hours)
        return _workspace_page(request, db, actor, workspace_id, {"new_invite": f"{s.base_url}/workspace-invite/{raw}"})

    return _ws_post(request, db, workspace_id, csrf, do, "")


@router.post("/w/{workspace_id}/members/{user_id}/role")
def workspace_role(workspace_id: str, user_id: str, request: Request, role: str = Form(...), csrf: str = Form(""), db: Session = DB):
    return _ws_post(request, db, workspace_id, csrf, lambda a: svc.change_workspace_role(db, a, workspace_id, user_id, role), "Role changed.")


@router.post("/w/{workspace_id}/members/{user_id}/remove")
def workspace_remove(workspace_id: str, user_id: str, request: Request, csrf: str = Form(""), db: Session = DB):
    def do(actor):
        svc.remove_workspace_member(db, actor, workspace_id, user_id)
        if user_id == str(actor.user.id):
            return _back("/", msg="You left the workspace.")
        return None

    return _ws_post(request, db, workspace_id, csrf, do, "Member removed.")


@router.get("/workspace-invite/{token}", response_class=HTMLResponse)
def workspace_invite_page(token: str, request: Request, db: Session = DB):
    actor = _actor(request, db)
    try:
        preview = svc.workspace_invite_preview(db, token)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user if actor else None, "message": e.message}, status=404)
    return _render(request, "workspace_invite.html", {"user": actor.user if actor else None, "preview": preview, "token": token})


@router.post("/workspace-invite/{token}")
def workspace_invite_accept(token: str, request: Request, csrf: str = Form(""), db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse(f"/login?next=/workspace-invite/{quote(token)}", status_code=303)
    try:
        _check_csrf(request, csrf)
        r = svc.accept_workspace_invite(db, actor, token)
        return _back(f"/w/{r['workspace_id']}", msg=f"You joined {r['name']} as {r['role']}.")
    except AppError as e:
        db.rollback()
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=e.status)


# ---------------------------------------------------------------- OAuth consent (C6)


@router.get("/oauth/consent", response_class=HTMLResponse)
def consent_page(request: Request, req: str = "", db: Session = DB):
    from . import oauth

    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse(f"/login?next={quote('/oauth/consent?req=' + req)}", status_code=303)
    try:
        pending, client = oauth.pending_request(db, req)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=404)
    from urllib.parse import urlparse

    # The address this request will really send access to. A client can register several, so
    # showing the first one would let a bad app display claude.ai and send the code elsewhere.
    redirect = pending.params["redirect_uri"]
    return _render(
        request,
        "consent.html",
        {
            "user": actor.user,
            "req": req,
            "client_name": client.get("client_name") or "An AI app",
            "redirect_host": urlparse(str(redirect)).netloc,
            "projects": svc.list_projects(db, actor),
        },
    )


@router.post("/oauth/consent")
def consent_post(
    request: Request,
    req: str = Form(...),
    decision: str = Form(...),
    project_id: str = Form(""),
    allow_write: bool = Form(False),
    csrf: str = Form(""),
    db: Session = DB,
):
    from . import oauth

    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        iss = oauth.issuer(request.app.state.settings.base_url)
        url = oauth.approve(db, actor, req, project_id, allow_write, iss) if decision == "approve" else oauth.deny(db, req, iss)
    except AppError as e:
        db.rollback()
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=e.status)
    return RedirectResponse(url, status_code=303)


# ---------------------------------------------------------------- invites


@router.get("/invite/{token}", response_class=HTMLResponse)
def invite_page(token: str, request: Request, db: Session = DB):
    actor = _actor(request, db)
    try:
        preview = svc.invite_preview(db, token)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user if actor else None, "message": e.message}, status=404)
    return _render(request, "invite.html", {"user": actor.user if actor else None, "preview": preview, "token": token})


@router.post("/invite/{token}")
def invite_accept(token: str, request: Request, csrf: str = Form(""), db: Session = DB):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse(f"/login?next=/invite/{quote(token)}", status_code=303)
    try:
        _check_csrf(request, csrf)
        r = svc.accept_invite(db, actor, token)
        return _back(f"/p/{r['project_id']}", msg=f"You joined {r['name']} as {r['role']}.")
    except AppError as e:
        db.rollback()
        return _back("/", err=e.message)


def error_page(request: Request, status: int, message: str) -> HTMLResponse:
    """An error for a person in a browser: a normal Relay page, not raw JSON."""
    return _render(request, "error.html", {"user": None, "message": message}, status=status)
