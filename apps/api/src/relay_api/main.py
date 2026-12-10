from __future__ import annotations

import hmac
import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine

from . import services as svc
from .api import router as api_router
from .config import Settings, load_settings
from .db import make_engine, make_sessionmaker, session_scope, transaction
from .errors import AppError, TooMany
from .storage import ObjectMissing, StorageError, make_storage

log = logging.getLogger("relay")


def _envelope(status: int, code: str, message: str, request: Request, details: dict | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"code": code, "message": message, "request_id": request.state.request_id, "details": details or {}},
    )


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings or load_settings()
    engine = engine or make_engine(settings.database_url)
    factory = make_sessionmaker(engine)

    app = FastAPI(title="Relay", version="0.1.0", docs_url="/v1/docs", openapi_url="/v1/openapi.json")
    app.state.settings = settings
    from .monitoring import Stats, configure_logging, log_request

    configure_logging(settings.log_format)
    app.state.stats = Stats()
    app.state.engine = engine
    app.state.session_factory = factory
    app.state.db_scope = lambda: session_scope(factory)
    app.state.transaction = lambda: transaction(factory)
    app.state.storage = make_storage(settings)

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
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            app.state.stats.record(500)
            log_request(request, 500, started)
            raise  # the catch-all handler below turns it into a clean 500
        app.state.stats.record(response.status_code)
        log_request(request, response.status_code, started)
        response.headers["X-Request-Id"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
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
        return _envelope(422, "invalid", "Request is not valid.", request, {"fields": fields})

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

    app.state.cleanup = CleanupTimer(app.state.transaction, settings.cleanup_minutes)
    app.router.on_startup.append(app.state.cleanup.start)
    app.router.on_shutdown.append(app.state.cleanup.stop)

    attach(app)  # mounted last so it only receives /mcp and OAuth metadata paths
    return app


def run() -> None:
    import os

    import uvicorn

    port = int(os.environ.get("RELAY_API_PORT", "8000"))
    uvicorn.run(create_app(), host="127.0.0.1", port=port)
