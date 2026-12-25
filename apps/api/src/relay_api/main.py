from __future__ import annotations

import hmac
import logging
import secrets
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DataError
from starlette.exceptions import HTTPException

from . import services as svc
from .api import router as api_router
from .config import Settings, load_settings
from .db import make_engine, make_sessionmaker, session_scope, transaction
from .errors import UNSTORABLE, AppError, TooMany
from .storage import ObjectMissing, StorageError, make_storage

log = logging.getLogger("relay")


def _envelope(status: int, code: str, message: str, request: Request, details: dict | None = None) -> Response:
    if _is_browser(request):
        from .web import error_page

        return error_page(request, status, message)
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": request.state.request_id, "details": details or {}},
    )


def _is_browser(request: Request) -> bool:
    """Someone opening a page or sending a form, not a program calling the API or the connector."""
    return "text/html" in request.headers.get("accept", "") and not request.url.path.startswith(("/v1/", "/mcp"))


def _docs(settings: Settings) -> dict:
    """The API docs page loads scripts from another site, so it is only served locally."""
    if settings.base_url.startswith("https://"):
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/v1/docs", "redoc_url": None, "openapi_url": "/v1/openapi.json"}


def _csp(request: Request) -> str:
    """Only Relay's own scripts run, and no other site can frame a page (so nobody can trick a
    person into clicking Allow). The consent form has no form-action rule because browsers apply
    it to the redirect back to the AI app as well."""
    rules = ["default-src 'self'", f"script-src 'nonce-{request.state.csp_nonce}'", "style-src 'self' 'unsafe-inline'",
             "img-src 'self' data:", "object-src 'none'", "base-uri 'none'", "frame-ancestors 'none'"]
    if request.url.path != "/oauth/consent":
        rules.append("form-action 'self'")
    return "; ".join(rules)


class BodyLimit:
    """Stop reading a request that is larger than any allowed upload. Form parsing would
    otherwise write the whole thing to disk before the upload size check sees it."""

    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > self.limit:
            request = Request(scope)
            mb = (self.limit - 1024 * 1024) // (1024 * 1024)
            text = f"That's too big: Relay takes files up to {mb} MB. Nothing was saved. Go back and pick a smaller one." if _is_browser(request) else "This request is larger than Relay accepts."
            return await _envelope(413, "too_large", text, request)(scope, receive, send)
        seen = 0

        async def limited():
            nonlocal seen
            msg = await receive()
            seen += len(msg.get("body", b""))
            return {"type": "http.disconnect"} if seen > self.limit else msg  # no length was declared

        await self.app(scope, limited, send)


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = engine or make_engine(settings.database_url)
    factory = make_sessionmaker(engine)

    app = FastAPI(title="Relay", version="0.1.0", **_docs(settings))
    app.add_middleware(BodyLimit, limit=settings.max_upload_bytes + 1024 * 1024)
    app.state.settings = settings
    from .monitoring import Stats, configure_logging, log_request

    configure_logging(settings.log_format)
    app.state.stats = Stats()
    app.state.engine = engine
    app.state.session_factory = factory
    app.state.db_scope = lambda: session_scope(factory)
    app.state.transaction = lambda: transaction(factory)
    app.state.storage = make_storage(settings)

    from . import reader
    from .mailer import Mailer

    reader.configure(settings.reader)

    app.state.mailer = Mailer(settings)

    from . import ratelimit as rl

    app.state.limits = rl.Limits()
    app.state.limiter = rl.Limiter()
    app.state.login_guard = (
        rl.LoginGuard(app.state.limits.login_failures, app.state.limits.lockout_seconds) if settings.rate_limits else None
    )

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):
        # Added before request_id, so request_id wraps it and the id is already set here.
        if not settings.rate_limits:
            return await call_next(request)
        kind = rl.classify(request.method, request.url.path)
        if kind is None:
            return await call_next(request)
        limits, limiter = app.state.limits, app.state.limiter
        ip = rl.client_ip(request.client, request.headers, settings.trust_proxy)
        checks = [("ip:" + ip, limits.per_ip)]
        if kind in ("auth", "oauth"):
            checks.append((f"{kind}:ip:{ip}", getattr(limits, kind)))
        else:
            who = rl.credential_key(request.headers, request.cookies, "relay_session") or "ip:" + ip
            checks.append((f"{kind}:{who}", getattr(limits, kind)))
            if kind == "upload":
                checks.append((f"general:{who}", limits.general))
        for key, rule in checks:
            wait = limiter.hit(key, rule)
            if wait:
                ra = rl.retry_after(wait)
                resp = _envelope(429, "rate_limited", f"Too many requests. Try again in {ra} seconds.", request, {"retry_after": ra})
                resp.headers["Retry-After"] = str(ra)
                return resp
        return await call_next(request)

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex[:16]
        request.state.csp_nonce = secrets.token_urlsafe(16)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            app.state.stats.record(500)
            log_request(request, 500, started)
            raise  # the catch-all handler below turns it into a clean 500
        if response.status_code == 404 and response.headers.get("content-type", "").startswith("text/plain") and _is_browser(request):
            # The connector is mounted last and answers every unknown address with bare text. It
            # also leaves its own app on the request, so put Relay's back for the page.
            request.scope["app"] = app
            response = _envelope(404, "not_found", "There's no page at this address.", request)
        app.state.stats.record(response.status_code)
        log_request(request, response.status_code, started)
        response.headers["X-Request-Id"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Relay's own pages need the address you came from, to return you to the same view and
        # file after a form. Other sites never get it.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if settings.base_url.startswith("https://"):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if response.headers.get("content-type", "").startswith("text/html") and request.url.path != "/v1/docs":
            response.headers["Content-Security-Policy"] = _csp(request)
        return response

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError):
        if exc.status >= 500:
            log.error("request %s failed: %s", request.state.request_id, exc.code)
        resp = _envelope(exc.status, exc.code, exc.message, request, exc.details)
        if isinstance(exc, TooMany):
            resp.headers["Retry-After"] = str(exc.retry_after)
        return resp

    @app.exception_handler(StorageError)
    async def storage_error(request: Request, exc: StorageError):
        log.error("request %s storage failure: %s", request.state.request_id, exc)
        if isinstance(exc, ObjectMissing):
            return _envelope(500, "file_unavailable", "This file's stored content is missing. An administrator has been notified in the logs.", request)
        return _envelope(503, "storage_unavailable", "File storage is unavailable or returned damaged data. Try again later.", request)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        rid = getattr(request.state, "request_id", None) or uuid.uuid4().hex[:16]
        request.state.request_id = rid
        log.error("request %s crashed: %s", rid, type(exc).__name__, exc_info=exc, extra={"fields": {"request_id": rid}})
        resp = _envelope(500, "internal", "Something went wrong on our side. Quote this request id if you report it.", request)
        resp.headers["X-Request-Id"] = rid
        return resp

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        fields = [".".join(str(p) for p in e.get("loc", [])) for e in exc.errors()]
        text = "Something was missing or wrong in that form or link. Go back and try again." if _is_browser(request) else "Request is not valid."
        return _envelope(422, "invalid", text, request, {"fields": fields})

    @app.exception_handler(DataError)
    async def unstorable(request: Request, exc: DataError):
        log.warning("request %s had a value the database can't hold", request.state.request_id)
        return _envelope(422, "invalid", UNSTORABLE, request)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if not _is_browser(request):
            return await http_exception_handler(request, exc)
        text = "There's no page at this address." if exc.status_code in (404, 405) else str(exc.detail)
        return _envelope(exc.status_code, "error", text, request)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ready")
    def ready():
        failed = []
        try:
            with app.state.transaction() as db:
                svc.health(db)
        except Exception as exc:
            log.error("readiness: database check failed: %s", type(exc).__name__)
            failed.append("database")
        try:
            app.state.storage.check()
        except Exception as exc:
            log.error("readiness: storage check failed: %s", type(exc).__name__)
            failed.append("storage")
        if failed:
            return JSONResponse(status_code=503, content={"status": "not_ready", "failed": failed})
        return {"status": "ready", "storage": app.state.storage.name}

    @app.get("/v1/admin/stats", include_in_schema=False)
    def admin_stats(request: Request):
        # Off unless RELAY_ADMIN_TOKEN is set; any wrong or missing token looks like no such page.
        expected = settings.admin_token
        auth = request.headers.get("authorization", "")
        sent = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not expected or not sent or not hmac.compare_digest(sent.encode(), expected.encode()):
            return _envelope(404, "not_found", "Not found.", request)
        cleanup = getattr(app.state, "cleanup", None)
        return app.state.stats.snapshot() | {
            "storage": app.state.storage.name,
            "rate_limits": settings.rate_limits,
            "last_cleanup": cleanup.last_result if cleanup else None,
        }

    app.include_router(api_router)

    from .web import router as web_router  # noqa: E402  (imports templates)

    app.include_router(web_router)

    from .filelinks import router as filelinks_router

    app.include_router(filelinks_router)

    from .analysis import run_after_upload

    app.state.after_upload = run_after_upload(app.state.storage)

    from .mcp_server import attach

    from .maintenance import CleanupTimer

    app.state.cleanup = CleanupTimer(app.state.transaction, settings.cleanup_minutes, app.state.storage)
    app.router.on_startup.append(app.state.cleanup.start)
    app.router.on_shutdown.append(app.state.cleanup.stop)

    attach(app)  # mounted last so it only receives /mcp and OAuth metadata paths
    return app


def run() -> None:
    import os

    import uvicorn

    port = int(os.environ.get("RELAY_API_PORT", "8000"))
    # No access log: it would write whole addresses, and some carry a one-time code after the "?".
    # Relay writes its own line for every request, without that part.
    app = create_app()
    from . import reader

    reader.warm_up()
    uvicorn.run(app, host="127.0.0.1", port=port, access_log=False)
