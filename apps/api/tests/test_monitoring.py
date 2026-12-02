"""S5: request logs without secrets, clean 500s with a traceable request id, readiness that
names what failed, and an admin stats page that's invisible without its token."""

import json
import logging
import shutil
from dataclasses import replace

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from relay_api.main import create_app
from relay_api.monitoring import JsonFormatter, Stats

SECRET = "rly_s_SUPERSECRETVALUE123"


def _crashing(app):
    def boom():
        raise RuntimeError("kaboom with detail")

    app.router.routes.insert(0, APIRoute("/v1/boom", boom, methods=["GET"]))
    return TestClient(app, raise_server_exceptions=False)


def test_unexpected_error_is_clean_and_traceable(app, caplog):
    c = _crashing(app)
    with caplog.at_level(logging.INFO, logger="relay"):
        r = c.get("/v1/boom")
    assert r.status_code == 500
    body = r.json()
    assert body["code"] == "internal" and body["request_id"]
    assert r.headers["X-Request-Id"] == body["request_id"]
    assert "kaboom" not in r.text and "Traceback" not in r.text and "RuntimeError" not in r.text
    crash = [rec for rec in caplog.records if rec.name == "relay" and rec.exc_info]
    assert crash and body["request_id"] in crash[0].getMessage()
    assert "kaboom with detail" in "".join(logging.Formatter().formatException(crash[0].exc_info))
    reqlog = [rec for rec in caplog.records if rec.name == "relay.request"]
    assert reqlog and reqlog[-1].fields["status"] == 500 and reqlog[-1].fields["request_id"] == body["request_id"]
    assert app.state.stats.snapshot()["server_errors"] == 1


def test_request_log_has_no_secrets(app, make_user, caplog):
    alice = make_user("Alice")
    pid = alice.new_project()
    c = alice.client
    c.cookies.set("relay_session", SECRET)
    with caplog.at_level(logging.INFO, logger="relay"):
        c.get(f"/v1/projects/{pid}/state?token={SECRET}&access_token={SECRET}", headers=alice.h)
        c.get("/v1/projects", headers={"Authorization": f"Bearer {SECRET}"})
        c.post("/v1/auth/login", json={"email": alice.email, "password": SECRET})
        alice.upload(pid, "secret.txt", SECRET.encode(), 0)
    assert caplog.records
    everything = "\n".join(repr(r.__dict__) + r.getMessage() for r in caplog.records)
    assert SECRET not in everything
    assert alice.token not in everything
    ok = [r for r in caplog.records if r.name == "relay.request" and r.fields["path"].endswith("/state")]
    assert ok[0].fields["path"] == f"/v1/projects/{pid}/state"  # path kept, query dropped
    assert ok[0].fields["user_id"]  # who did it is recorded
    assert ok[0].fields["ms"] >= 0


def test_sql_errors_hide_values(app):
    from relay_api.db import make_engine

    assert make_engine(str(app.state.engine.url)).hide_parameters is True


def test_json_log_format():
    rec = logging.LogRecord("relay.request", logging.INFO, __file__, 1, "GET /x 200", None, None)
    rec.fields = {"request_id": "abc", "status": 200}
    line = json.loads(JsonFormatter().format(rec))
    assert line["request_id"] == "abc" and line["status"] == 200 and line["level"] == "info" and line["time"]
    try:
        raise ValueError("inner")
    except ValueError:
        import sys

        rec2 = logging.LogRecord("relay", logging.ERROR, __file__, 1, "crash", None, sys.exc_info())
    assert "ValueError: inner" in json.loads(JsonFormatter().format(rec2))["trace"]


def test_ready_names_database(app):
    c = TestClient(app)
    assert c.get("/ready").json()["status"] == "ready"

    class Down:
        def __enter__(self):
            raise ConnectionError("db down")

        def __exit__(self, *a):
            return False

    app.state.transaction = lambda: Down()
    r = c.get("/ready")
    assert r.status_code == 503 and r.json() == {"status": "not_ready", "failed": ["database"]}
    assert c.get("/health").status_code == 200  # liveness stays up


def test_ready_names_storage(app):
    shutil.rmtree(app.state.storage.root)
    r = TestClient(app).get("/ready")
    assert r.status_code == 503 and r.json()["failed"] == ["storage"]


@pytest.mark.parametrize("configured,sent,expect", [
    ("", None, 404), ("", "anything", 404),
    ("admin-secret-1234567890", None, 404), ("admin-secret-1234567890", "wrong", 404),
    ("admin-secret-1234567890", "admin-secret-1234567890", 200),
])
def test_admin_stats_access(app, configured, sent, expect):
    a = create_app(replace(app.state.settings, admin_token=configured), engine=app.state.engine)
    c = TestClient(a)
    h = {"Authorization": f"Bearer {sent}"} if sent else {}
    r = c.get("/v1/admin/stats", headers=h)
    assert r.status_code == expect
    if expect == 404:
        assert r.json()["code"] == "not_found" and "admin" not in r.text.lower()
    else:
        s = r.json()
        assert set(s) >= {"uptime_seconds", "requests", "rate_limited", "server_errors", "storage", "last_cleanup"}
        assert "@" not in r.text  # no user data


def test_stats_count_by_class():
    s = Stats()
    for code in (200, 201, 302, 404, 429, 500, 503):
        s.record(code)
    snap = s.snapshot()
    assert snap["requests"] == {"2xx": 2, "3xx": 1, "4xx": 2, "5xx": 2}
    assert snap["rate_limited"] == 1 and snap["server_errors"] == 2


def test_rate_limited_requests_are_counted(app):
    a = create_app(replace(app.state.settings, rate_limits=True), engine=app.state.engine)
    from relay_api.ratelimit import Rule

    a.state.limits = replace(a.state.limits, auth=Rule(1, 60))
    c = TestClient(a)
    for _ in range(3):
        c.post("/v1/auth/login", json={"email": "x@example.com", "password": "y" * 12})
    assert a.state.stats.snapshot()["rate_limited"] == 2
