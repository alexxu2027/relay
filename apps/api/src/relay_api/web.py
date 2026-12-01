"""Server-rendered pages for milestone 1 (ADR 0017). Cookie session plus CSRF token on every form."""

from __future__ import annotations

import hmac
import secrets
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from . import services as svc
from .api import CSRF_COOKIE, SESSION_COOKIE, get_db
from .errors import AppError, Unauthorized

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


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
    if not cookie or not sent or not hmac.compare_digest(cookie, sent):
        raise Unauthorized("Your session form expired. Reload the page and try again.")


def _actor(request: Request, db: Session) -> svc.Actor | None:
    tok = request.cookies.get(SESSION_COOKIE)
    if not tok:
        return None
    try:
        a = svc.authenticate(db, tok, "web")
    except AppError:
        return None
    return a if a.token.kind == "session" else None


def _back(url: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
    sep = "&" if "?" in url else "?"
    if msg:
        url += f"{sep}msg={quote(msg)}"
    elif err:
        url += f"{sep}err={quote(err)}"
    return RedirectResponse(url, status_code=303)


def _safe_next(nxt: str | None) -> str:
    return nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else "/"


# ---------------------------------------------------------------- auth pages


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str | None = None):
    return _render(request, "auth.html", {"mode": "login", "next": _safe_next(next)})


@router.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request, next: str | None = None):
    return _render(request, "auth.html", {"mode": "signup", "next": _safe_next(next)})


def _start_session(request: Request, db: Session, email: str, password: str, nxt: str) -> Response:
    raw, _ = svc.login(db, email, password, request.app.state.settings.session_days)
    resp = RedirectResponse(_safe_next(nxt), status_code=303)
    s = request.app.state.settings
    resp.set_cookie(SESSION_COOKIE, raw, httponly=True, samesite="lax", secure=s.cookie_secure, max_age=s.session_days * 86400)
    return resp


@router.post("/login")
def login_post(request: Request, email: str = Form(...), password: str = Form(...), csrf: str = Form(""), next: str = Form("/"), db: Session = Depends(get_db)):
    try:
        _check_csrf(request, csrf)
        return _start_session(request, db, email, password, next)
    except AppError as e:
        return _back(f"/login?next={quote(_safe_next(next))}", err=e.message)


@router.post("/signup")
def signup_post(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    display_name: str = Form(...),
    csrf: str = Form(""),
    next: str = Form("/"),
    db: Session = Depends(get_db),
):
    try:
        _check_csrf(request, csrf)
        svc.signup(db, email, password, display_name)
        db.flush()
        return _start_session(request, db, email, password, next)
    except AppError as e:
        db.rollback()
        return _back(f"/signup?next={quote(_safe_next(next))}", err=e.message)


@router.post("/logout")
def logout_post(request: Request, csrf: str = Form(""), db: Session = Depends(get_db)):
    actor = _actor(request, db)
    if actor is not None and hmac.compare_digest(request.cookies.get(CSRF_COOKIE, ""), csrf):
        svc.logout(db, actor)
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# ---------------------------------------------------------------- projects


@router.get("/", response_class=HTMLResponse)
def home(request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    return _render(request, "home.html", {"user": actor.user, "projects": svc.list_projects(db, actor)})


@router.post("/projects")
def create_project(request: Request, name: str = Form(...), csrf: str = Form(""), db: Session = Depends(get_db)):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        p = svc.create_project(db, actor, name)
        return _back(f"/p/{p.id}", msg="Project created.")
    except AppError as e:
        db.rollback()
        return _back("/", err=e.message)


def _project_page(request: Request, db: Session, actor: svc.Actor, project_id: str, extra: dict | None = None):
    state = svc.get_state(db, actor, project_id)
    ctx = svc.get_context(db, actor, project_id, include_drafts=False)
    items = svc.list_log(db, actor, project_id)
    return _render(
        request,
        "project.html",
        {
            "user": actor.user,
            "state": state,
            "items": items,
            "brief": ctx["brief_markdown"],
            "events": svc.events_since(db, actor, project_id, max(0, state["revision"] - 25), 25)["events"][::-1],
            "tokens": svc.list_access_tokens(db, actor, project_id),
            "receipts": svc.last_receipts(db, actor, project_id),
            "can_write": state["your_role"] in ("owner", "editor"),
            "is_owner": state["your_role"] == "owner",
            "base_url": request.app.state.settings.base_url,
            **(extra or {}),
        },
    )


@router.get("/p/{project_id}", response_class=HTMLResponse)
def project_page(project_id: str, request: Request, db: Session = Depends(get_db)):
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
        return _back(f"/p/{project_id}", msg=ok)
    except AppError as e:
        db.rollback()
        return _back(f"/p/{project_id}", err=e.message)


@router.post("/p/{project_id}/files")
def upload_file(
    project_id: str,
    request: Request,
    file: UploadFile = File(...),
    expected_version: int = Form(0),
    note: str = Form(""),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    s = request.app.state.settings

    def do(actor):
        data = file.file.read(s.max_upload_bytes + 1)
        r = svc.upload_version(db, request.app.state.storage, actor, project_id, file.filename or "", data, expected_version, None, s.max_upload_bytes, note)
        hook = request.app.state.after_upload
        if hook is not None and r["created"]:
            hook(db, actor, project_id, r)
        if not r["created"]:
            return _back(f"/p/{project_id}", msg=f"{r['name']} is identical to v{r['version']}; nothing new stored.")
        return _back(f"/p/{project_id}", msg=f"Uploaded {r['name']} v{r['version']}.")

    return _post(request, db, project_id, csrf, do, "")


@router.get("/p/{project_id}/files/{artifact_id}/download")
def download(project_id: str, artifact_id: str, request: Request, version: int | None = None, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        art, ver = svc.get_version(db, actor, project_id, artifact_id, version)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=e.status)
    return Response(
        request.app.state.storage.get(ver.storage_key),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="v{ver.version}_{art.name}"'},
    )


@router.post("/p/{project_id}/log")
def add_note(
    project_id: str,
    request: Request,
    kind: str = Form("finding"),
    text: str = Form(...),
    reason: str = Form(""),
    accept_now: bool = Form(False),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    return _post(request, db, project_id, csrf, lambda a: svc.add_log_item(db, a, project_id, kind, text, reason, None, None, accept_now), "Added to the project log.")


@router.post("/p/{project_id}/log/{item_id}/review")
def review(
    project_id: str,
    item_id: str,
    request: Request,
    action: str = Form(...),
    expected_revision: int = Form(...),
    reason: str = Form(""),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    return _post(request, db, project_id, csrf, lambda a: svc.review_log_item(db, a, project_id, item_id, action, expected_revision, reason), "Saved.")


@router.post("/p/{project_id}/editing/{artifact_id}")
def editing(project_id: str, artifact_id: str, request: Request, release: bool = Form(False), csrf: str = Form(""), db: Session = Depends(get_db)):
    return _post(request, db, project_id, csrf, lambda a: svc.claim_editing(db, a, project_id, artifact_id, release), "Saved.")


@router.post("/p/{project_id}/invite")
def invite(project_id: str, request: Request, role: str = Form("editor"), csrf: str = Form(""), db: Session = Depends(get_db)):
    s = request.app.state.settings

    def do(actor):
        raw, inv = svc.create_invite(db, actor, project_id, role, s.invite_hours)
        return _project_page(request, db, actor, project_id, {"new_invite": f"{s.base_url}/invite/{raw}", "invite_hours": s.invite_hours})

    return _post(request, db, project_id, csrf, do, "")


@router.post("/p/{project_id}/tokens")
def new_token(
    project_id: str,
    request: Request,
    name: str = Form("AI connector"),
    can_write: bool = Form(False),
    csrf: str = Form(""),
    db: Session = Depends(get_db),
):
    s = request.app.state.settings

    def do(actor):
        raw, _ = svc.create_access_token(db, actor, project_id, name, can_write, s.access_token_days)
        return _project_page(request, db, actor, project_id, {"new_token": raw})

    return _post(request, db, project_id, csrf, do, "")


@router.post("/p/{project_id}/tokens/{token_id}/revoke")
def revoke_token(project_id: str, token_id: str, request: Request, csrf: str = Form(""), db: Session = Depends(get_db)):
    return _post(request, db, project_id, csrf, lambda a: svc.revoke_access_token(db, a, token_id), "Token revoked.")


# ---------------------------------------------------------------- OAuth consent (C6)


@router.get("/oauth/consent", response_class=HTMLResponse)
def consent_page(request: Request, req: str = "", db: Session = Depends(get_db)):
    from . import oauth

    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse(f"/login?next={quote('/oauth/consent?req=' + req)}", status_code=303)
    try:
        _, client = oauth.pending_request(db, req)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=404)
    from urllib.parse import urlparse

    redirect = (client.get("redirect_uris") or [""])[0]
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
    db: Session = Depends(get_db),
):
    from . import oauth

    actor = _actor(request, db)
    if actor is None:
        return RedirectResponse("/login", status_code=303)
    try:
        _check_csrf(request, csrf)
        url = oauth.approve(db, actor, req, project_id, allow_write) if decision == "approve" else oauth.deny(db, req)
    except AppError as e:
        db.rollback()
        return _render(request, "error.html", {"user": actor.user, "message": e.message}, status=e.status)
    return RedirectResponse(url, status_code=303)


# ---------------------------------------------------------------- invites


@router.get("/invite/{token}", response_class=HTMLResponse)
def invite_page(token: str, request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    try:
        preview = svc.invite_preview(db, token)
    except AppError as e:
        return _render(request, "error.html", {"user": actor.user if actor else None, "message": e.message}, status=404)
    return _render(request, "invite.html", {"user": actor.user if actor else None, "preview": preview, "token": token})


@router.post("/invite/{token}")
def invite_accept(token: str, request: Request, csrf: str = Form(""), db: Session = Depends(get_db)):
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
