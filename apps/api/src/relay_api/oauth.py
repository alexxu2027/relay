"""OAuth 2.1 authorization server for the connector (C6), built on the MCP SDK's provider
interface. The SDK serves the protocol endpoints (/.well-known metadata, /register, /authorize,
/token, /revoke) and checks PKCE; this module stores clients, codes and tokens.

Design:
- Dynamic client registration is open, as MCP hosts expect.
- /authorize sends the user to Relay's consent page (/oauth/consent). There they sign in, pick
  ONE project and choose read-only or read-and-write.
- Codes are single-use, expire in 5 minutes, and are bound to client, redirect URI and PKCE
  challenge.
- Access tokens are ordinary project-scoped access tokens (auth_tokens, kind 'access'),
  1 hour. Refresh tokens are 30 days and rotate on every use.
- Everything is stored as SHA-256 hashes. Revoking either token kills both.
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from typing import Any

import anyio
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from sqlalchemy import select

from . import security
from . import services as svc
from .errors import AppError
from .models import AuthToken, OAuthClient, OAuthCode, OAuthPending, OAuthRefreshToken, utcnow

ACCESS_SECONDS = 3600
REFRESH_DAYS = 30
CODE_SECONDS = 300
PENDING_SECONDS = 900
SCOPES = ["read", "write"]
# Asking for this is how some apps (ChatGPT) say they want to stay connected. Relay always gives
# a refresh token, so it only has to be known, not decided on.
KNOWN_SCOPES = [*SCOPES, "offline_access"]


def issuer(base_url: str) -> str:
    """Exactly as the metadata writes it; apps compare the two letter by letter (RFC 9207)."""
    return str(AnyHttpUrl(base_url))


def _scopes(can_write: bool) -> list[str]:
    return ["read", "write"] if can_write else ["read"]


class RelayOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, app_state, resource: str):
        self.state = app_state
        self.resource = resource
        self.base = app_state.settings.base_url

    async def _run(self, fn, *args):
        def work():
            with self.state.transaction() as db:
                return fn(db, *args)

        return await anyio.to_thread.run_sync(work)

    # ---------------------------------------------------------------- clients

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        def fn(db):
            c = db.get(OAuthClient, client_id)
            if c is None:
                return None
            info = OAuthClientInformationFull.model_validate(c.info)
            # Apps registered before offline_access was known may ask for it now.
            info.scope = " ".join(dict.fromkeys([*(info.scope or "").split(), *KNOWN_SCOPES])) if info.scope else info.scope
            return info

        return await self._run(fn)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        def fn(db):
            db.add(OAuthClient(client_id=client_info.client_id, info=client_info.model_dump(mode="json")))

        await self._run(fn)

    # ---------------------------------------------------------------- authorize -> consent page

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        handle = secrets.token_urlsafe(24)

        def fn(db):
            db.add(
                OAuthPending(
                    id=security.token_hash(handle),
                    client_id=client.client_id,
                    params=params.model_dump(mode="json"),
                    expires_at=utcnow() + timedelta(seconds=PENDING_SECONDS),
                )
            )

        await self._run(fn)
        return f"{self.base}/oauth/consent?req={handle}"

    # ---------------------------------------------------------------- codes

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        def fn(db):
            c = db.get(OAuthCode, security.token_hash(authorization_code))
            if c is None or c.client_id != client.client_id or c.used_at is not None or c.expires_at <= utcnow():
                return None
            p = c.params
            return AuthorizationCode(
                code=authorization_code,
                scopes=_scopes(c.can_write),
                expires_at=c.expires_at.timestamp(),
                client_id=c.client_id,
                code_challenge=p["code_challenge"],
                redirect_uri=p["redirect_uri"],
                redirect_uri_provided_explicitly=p["redirect_uri_provided_explicitly"],
                resource=p.get("resource"),
                subject=str(c.user_id),
            )

        return await self._run(fn)

    def _issue(self, db, client_id: str, user_id, project_id, can_write: bool, resource: str | None) -> OAuthToken:
        raw_access = security.new_token("access")
        client = db.get(OAuthClient, client_id)
        name = (client.info.get("client_name") or "OAuth client")[:80] if client else "OAuth client"
        at = AuthToken(
            user_id=user_id,
            token_hash=security.token_hash(raw_access),
            kind="access",
            name=f"Connector: {name}",
            project_id=project_id,
            can_write=can_write,
            expires_at=utcnow() + timedelta(seconds=ACCESS_SECONDS),
        )
        db.add(at)
        db.flush()
        raw_refresh = "rly_r_" + secrets.token_urlsafe(32)
        db.add(
            OAuthRefreshToken(
                token_hash=security.token_hash(raw_refresh),
                client_id=client_id,
                user_id=user_id,
                project_id=project_id,
                can_write=can_write,
                resource=resource,
                access_token_id=at.id,
                expires_at=utcnow() + timedelta(days=REFRESH_DAYS),
            )
        )
        return OAuthToken(
            access_token=raw_access,
            token_type="Bearer",
            expires_in=ACCESS_SECONDS,
            scope=" ".join(_scopes(can_write)),
            refresh_token=raw_refresh,
        )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        def fn(db):
            c = db.scalar(
                select(OAuthCode).where(OAuthCode.code_hash == security.token_hash(authorization_code.code)).with_for_update()
            )
            if c is None or c.used_at is not None or c.client_id != client.client_id:
                raise TokenError("invalid_grant", "authorization code already used or invalid")
            c.used_at = utcnow()
            return self._issue(db, c.client_id, c.user_id, c.project_id, c.can_write, c.params.get("resource"))

        return await self._run(fn)

    # ---------------------------------------------------------------- refresh

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        def fn(db):
            r = db.get(OAuthRefreshToken, security.token_hash(refresh_token))
            if r is None or r.client_id != client.client_id or r.revoked_at is not None or r.expires_at <= utcnow():
                return None
            return RefreshToken(
                token=refresh_token, client_id=r.client_id, scopes=[*_scopes(r.can_write), "offline_access"],
                expires_at=int(r.expires_at.timestamp()), resource=r.resource, subject=str(r.user_id),
            )

        return await self._run(fn)

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        def fn(db):
            r = db.scalar(
                select(OAuthRefreshToken).where(OAuthRefreshToken.token_hash == security.token_hash(refresh_token.token)).with_for_update()
            )
            if r is None or r.revoked_at is not None:
                raise TokenError("invalid_grant", "refresh token revoked")
            # The user must still be a member; a removed member's refresh fails.
            role = svc.effective_role(db, r.project_id, r.user_id)
            if role is None:
                r.revoked_at = utcnow()
                raise TokenError("invalid_grant", "access to the project was removed")
            can_write = r.can_write and role in ("owner", "editor") and (not scopes or "write" in scopes)
            r.revoked_at = utcnow()  # rotate
            if r.access_token_id:
                old = db.get(AuthToken, r.access_token_id)
                if old is not None and old.revoked_at is None:
                    old.revoked_at = utcnow()
            return self._issue(db, r.client_id, r.user_id, r.project_id, can_write, r.resource)

        return await self._run(fn)

    # ---------------------------------------------------------------- access tokens and revocation

    async def load_access_token(self, token: str) -> AccessToken | None:
        def fn(db):
            try:
                actor = svc.authenticate(db, token, "connector")
            except AppError:
                return None
            if actor.token.kind != "access":
                return None
            # OAuth-issued tokens report their OAuth client (needed for /revoke); static tokens
            # from the project page get a private pseudo-client id.
            oauth_client = db.scalar(
                select(OAuthRefreshToken.client_id).where(OAuthRefreshToken.access_token_id == actor.token.id).limit(1)
            )
            return AccessToken(
                token=token,
                client_id=oauth_client or f"relay-token:{actor.token.id}",
                scopes=_scopes(actor.token.can_write),
                expires_at=int(actor.token.expires_at.timestamp()),
                resource=self.resource,
                subject=str(actor.user.id),
            )

        return await self._run(fn)

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        def fn(db):
            now = utcnow()
            h = security.token_hash(token.token)
            r = db.get(OAuthRefreshToken, h)
            if r is not None:
                r.revoked_at = r.revoked_at or now
                if r.access_token_id:
                    at = db.get(AuthToken, r.access_token_id)
                    if at is not None:
                        at.revoked_at = at.revoked_at or now
                return
            at = db.scalar(select(AuthToken).where(AuthToken.token_hash == h))
            if at is not None:
                at.revoked_at = at.revoked_at or now
                for rt in db.scalars(select(OAuthRefreshToken).where(OAuthRefreshToken.access_token_id == at.id)).all():
                    rt.revoked_at = rt.revoked_at or now

        await self._run(fn)


# ---------------------------------------------------------------- consent (used by web.py)


def pending_request(db, handle: str) -> tuple[OAuthPending, dict]:
    p = db.get(OAuthPending, security.token_hash(handle or ""))
    if p is None or p.expires_at <= utcnow():
        raise svc.NotFound("This sign-in request expired. Start the connection again from your AI app.")
    client = db.get(OAuthClient, p.client_id)
    return p, client.info if client else {}


def approve(db, actor: svc.Actor, handle: str, project_id: Any, allow_write: bool, iss: str) -> str:
    """Create a code for the chosen project and return the redirect URL back to the client."""
    from mcp.server.auth.provider import construct_redirect_uri

    if not actor.is_person_session:
        raise svc.Forbidden("Sign in to approve.")
    p, _ = pending_request(db, handle)
    project, role = svc._membership(db, actor, project_id, "read")
    can_write = bool(allow_write) and role in ("owner", "editor")
    code = secrets.token_urlsafe(32)
    db.add(
        OAuthCode(
            code_hash=security.token_hash(code),
            client_id=p.client_id,
            user_id=actor.user.id,
            project_id=project.id,
            can_write=can_write,
            params=p.params,
            expires_at=utcnow() + timedelta(seconds=CODE_SECONDS),
        )
    )
    db.delete(p)
    return construct_redirect_uri(p.params["redirect_uri"], code=code, state=p.params.get("state"), iss=iss)


def deny(db, handle: str, iss: str) -> str:
    from mcp.server.auth.provider import construct_redirect_uri

    p, _ = pending_request(db, handle)
    db.delete(p)
    return construct_redirect_uri(
        p.params["redirect_uri"], error="access_denied", error_description="The user declined.", state=p.params.get("state"), iss=iss
    )
