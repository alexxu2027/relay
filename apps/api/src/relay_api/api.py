"""JSON API under /v1. Bearer token (session or access token) or the web session cookie
(with CSRF header for changes)."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import guard
from . import accounts
from . import services as svc
from .errors import Unauthorized

router = APIRouter(prefix="/v1")

SESSION_COOKIE = "relay_session"
CSRF_COOKIE = "relay_csrf"


def get_db(request: Request):
    yield from request.app.state.db_scope()


# scope="function": commit BEFORE the response is sent, so a collaborator who reads right
# after a write always sees it (found by CI: the folder helper raced the commit).
DB = Depends(get_db, scope="function")


def bearer(request: Request) -> tuple[str | None, bool]:
    """Returns (token, from_cookie)."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), False
    tok = request.cookies.get(SESSION_COOKIE)
    return tok, tok is not None


def get_actor(request: Request, db: Session = DB) -> svc.Actor:
    token, from_cookie = bearer(request)
    if from_cookie and request.method not in ("GET", "HEAD", "OPTIONS"):
        sent = request.headers.get("x-csrf-token", "")
        if not sent or not hmac.compare_digest(sent.encode(), request.cookies.get(CSRF_COOKIE, "").encode()):
            raise Unauthorized("Missing or invalid CSRF token.")
    client = request.headers.get("x-relay-client", "")
    via = "sync" if client == "sync" else ("web" if from_cookie else "api")
    actor = svc.authenticate(db, token, via)
    request.state.user_id = str(actor.user.id)  # for the request log
    return actor


# ---------------------------------------------------------------- auth


class SignupIn(BaseModel):
    email: str
    password: str
    display_name: str
    invite: str | None = None  # needed when RELAY_SIGNUP=invite


class LoginIn(BaseModel):
    email: str
    password: str
    code: str | None = None  # needed when two-step sign-in is on


@router.post("/auth/signup", status_code=201)
def signup(body: SignupIn, request: Request, db: Session = DB):
    if request.app.state.settings.signup == "invite":
        svc.check_signup_allowed(db, body.invite)
    user = svc.signup(db, body.email, body.password, body.display_name)
    accounts.ask_to_confirm(db, request.app.state.mailer, request.app.state.settings.base_url, user)
    return {"user_id": str(user.id), "email": user.email, "display_name": user.display_name, "confirm_email": user.confirm_email}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, db: Session = DB):
    raw, tok = accounts.login(db, body.email, body.password, request.app.state.settings.session_days, request.app.state.login_guard, body.code, request.app.state.mailer.on)
    return {"token": raw, "expires_at": svc._iso(tok.expires_at)}


@router.post("/auth/logout", status_code=204)
def logout(actor: svc.Actor = Depends(get_actor), db: Session = DB):
    svc.logout(db, actor)
    return Response(status_code=204)


@router.get("/me")
def me(actor: svc.Actor = Depends(get_actor)):
    return {
        "user_id": str(actor.user.id),
        "display_name": actor.user.display_name,
        "token_kind": actor.token.kind,
        "token_project_id": str(actor.token.project_id) if actor.token.project_id else None,
        "can_write": actor.token.kind == "session" or actor.token.can_write,
    }


# ---------------------------------------------------------------- tokens


class TokenIn(BaseModel):
    project_id: str
    name: str = "access token"
    can_write: bool = False
    days: int = Field(default=30, ge=1, le=365)


@router.post("/tokens", status_code=201)
def create_token(body: TokenIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    raw, tok = svc.create_access_token(db, actor, body.project_id, body.name, body.can_write, body.days)
    return {"id": str(tok.id), "token": raw, "expires_at": svc._iso(tok.expires_at), "can_write": tok.can_write,
            "note": "Shown once. Store it somewhere safe."}


@router.get("/projects/{project_id}/tokens")
def list_tokens(project_id: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return {"tokens": svc.list_access_tokens(db, actor, project_id)}


@router.post("/tokens/{token_id}/revoke", status_code=204)
def revoke_token(token_id: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    svc.revoke_access_token(db, actor, token_id)
    return Response(status_code=204)


# ---------------------------------------------------------------- projects


class ProjectIn(BaseModel):
    name: str
    workspace_id: str | None = None


@router.post("/projects", status_code=201)
def create_project(body: ProjectIn, request: Request, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    p = svc.create_project(db, actor, body.name, request.app.state.settings.max_projects_per_user, body.workspace_id)
    return {"project_id": str(p.id), "name": p.name, "revision": p.revision, "workspace_id": str(p.workspace_id)}


@router.get("/projects")
def list_projects(actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return {"projects": svc.list_projects(db, actor)}


@router.get("/projects/{project_id}/state")
def state(project_id: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.get_state(db, actor, project_id)


class InviteIn(BaseModel):
    role: str = "editor"


@router.post("/projects/{project_id}/invites", status_code=201)
def create_invite(project_id: str, body: InviteIn, request: Request, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    s = request.app.state.settings
    raw, inv = svc.create_invite(db, actor, project_id, body.role, s.invite_hours)
    return {"invite_url": f"{s.base_url}/invite/{raw}", "token": raw, "role": inv.role, "expires_at": svc._iso(inv.expires_at)}


@router.post("/invites/{token}/accept")
def accept_invite(token: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.accept_invite(db, actor, token)


class MemberIn(BaseModel):
    user_id: str
    role: str


class RoleIn(BaseModel):
    role: str


@router.post("/projects/{project_id}/members", status_code=201)
def add_project_member(project_id: str, body: MemberIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.add_project_member(db, actor, project_id, body.user_id, body.role)


@router.post("/projects/{project_id}/members/{user_id}/role")
def change_project_role(project_id: str, user_id: str, body: RoleIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.change_project_role(db, actor, project_id, user_id, body.role)


@router.post("/projects/{project_id}/members/{user_id}/remove")
def remove_project_member(project_id: str, user_id: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.remove_project_member(db, actor, project_id, user_id)


# ---------------------------------------------------------------- workspaces


class WorkspaceIn(BaseModel):
    name: str


class WorkspaceInviteIn(BaseModel):
    role: str = "member"


@router.post("/workspaces", status_code=201)
def create_workspace(body: WorkspaceIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    ws = svc.create_workspace(db, actor, body.name)
    return {"workspace_id": str(ws.id), "name": ws.name}


@router.get("/workspaces")
def list_workspaces(actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return {"workspaces": svc.list_workspaces(db, actor)}


@router.get("/workspaces/{workspace_id}")
def get_workspace(workspace_id: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.get_workspace(db, actor, workspace_id)


@router.post("/workspaces/{workspace_id}/rename")
def rename_workspace(workspace_id: str, body: WorkspaceIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.rename_workspace(db, actor, workspace_id, body.name)


@router.post("/workspaces/{workspace_id}/invites", status_code=201)
def create_workspace_invite(workspace_id: str, body: WorkspaceInviteIn, request: Request, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    s = request.app.state.settings
    raw, inv = svc.create_workspace_invite(db, actor, workspace_id, body.role, s.invite_hours)
    return {"invite_url": f"{s.base_url}/workspace-invite/{raw}", "token": raw, "role": inv.role, "expires_at": svc._iso(inv.expires_at)}


@router.post("/workspace-invites/{token}/accept")
def accept_workspace_invite(token: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.accept_workspace_invite(db, actor, token)


@router.post("/workspaces/{workspace_id}/members/{user_id}/role")
def change_workspace_role(workspace_id: str, user_id: str, body: RoleIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.change_workspace_role(db, actor, workspace_id, user_id, body.role)


@router.post("/workspaces/{workspace_id}/members/{user_id}/remove")
def remove_workspace_member(workspace_id: str, user_id: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.remove_workspace_member(db, actor, workspace_id, user_id)


# ---------------------------------------------------------------- files


@router.post("/projects/{project_id}/files", status_code=201)
def upload(
    project_id: str,
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    expected_version: int = Form(...),
    sha256: str | None = Form(default=None),
    name: str | None = Form(default=None),
    note: str = Form(default=""),
    actor: svc.Actor = Depends(get_actor),
    db: Session = DB,
):
    s = request.app.state.settings
    data = file.file.read(s.max_upload_bytes + 1)
    result = svc.upload_version(
        db, request.app.state.storage, actor, project_id, name or file.filename or "", data,
        expected_version, sha256, s.max_upload_bytes, note, s.project_quota_bytes,
    )
    hook = getattr(request.app.state, "after_upload", None)
    if hook is not None and result["created"]:
        result = hook(db, actor, project_id, result)
    if not result["created"]:
        response.status_code = 200
    return result


@router.get("/projects/{project_id}/files/{artifact_id}/versions")
def versions(project_id: str, artifact_id: str, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return {"versions": svc.list_versions(db, actor, project_id, artifact_id)}


@router.get("/projects/{project_id}/files/{artifact_id}/content")
def content(
    project_id: str,
    artifact_id: str,
    request: Request,
    version: int | None = Query(default=None),
    actor: svc.Actor = Depends(get_actor),
    db: Session = DB,
):
    art, ver = svc.get_version(db, actor, project_id, artifact_id, version)
    data = request.app.state.storage.get(ver.storage_key)
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": svc.content_disposition(art.name),
            "X-Relay-Version": str(ver.version),
            "X-Relay-Sha256": ver.sha256,
        },
    )


@router.get("/projects/{project_id}/files/{artifact_id}/analysis")
def analysis(
    project_id: str,
    artifact_id: str,
    version: int | None = Query(default=None),
    actor: svc.Actor = Depends(get_actor),
    db: Session = DB,
):
    art, ver = svc.get_version(db, actor, project_id, artifact_id, version)
    return {"name": art.name, "version": ver.version, "status": ver.analysis_status, "error": ver.analysis_error, "analysis": ver.analysis}


class EditingIn(BaseModel):
    release: bool = False


@router.post("/projects/{project_id}/files/{artifact_id}/editing")
def editing(project_id: str, artifact_id: str, body: EditingIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.claim_editing(db, actor, project_id, artifact_id, release=body.release)


# ---------------------------------------------------------------- log


class LogIn(BaseModel):
    kind: str = "finding"
    text: str
    reason: str = ""
    source: dict[str, Any] | None = None
    accept_now: bool = False


@router.post("/projects/{project_id}/log", status_code=201)
def add_log(
    project_id: str,
    body: LogIn,
    response: Response,
    idempotency_key: str | None = Header(default=None),
    actor: svc.Actor = Depends(get_actor),
    db: Session = DB,
):
    item = svc.add_log_item(db, actor, project_id, body.kind, body.text, body.reason, body.source, idempotency_key, body.accept_now)
    if item.get("replayed"):
        response.status_code = 200
    return item


@router.get("/projects/{project_id}/log")
def get_log(project_id: str, status: str | None = None, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    statuses = set(status.split(",")) if status else None
    return {"items": svc.list_log(db, actor, project_id, statuses)}


class ReviewIn(BaseModel):
    action: str
    expected_revision: int
    reason: str = ""


@router.post("/projects/{project_id}/log/{item_id}/review")
def review(project_id: str, item_id: str, body: ReviewIn, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.review_log_item(db, actor, project_id, item_id, body.action, body.expected_revision, body.reason)


# ---------------------------------------------------------------- context and events


@router.get("/projects/{project_id}/context")
def context(project_id: str, include_drafts: bool = False, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return guard.protect(svc.get_context(db, actor, project_id, include_drafts))


@router.get("/projects/{project_id}/events")
def events(project_id: str, after_seq: int = 0, limit: int = 100, actor: svc.Actor = Depends(get_actor), db: Session = DB):
    return svc.events_since(db, actor, project_id, after_seq, limit)
