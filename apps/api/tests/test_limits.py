"""S3: rate limits, failed-login lockout and quotas. A fake clock drives time, so nothing sleeps."""

import threading
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from conftest import User
from relay_api.main import create_app
from relay_api.ratelimit import Limiter, Limits, LoginGuard, Rule, classify, client_ip


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def lapp(app, clock):
    """The test app with limits switched on, small numbers, and the fake clock."""
    lim = replace(app.state.settings, rate_limits=True)
    a = create_app(lim, engine=app.state.engine)
    a.state.limits = Limits(auth=Rule(3, 60), oauth=Rule(3, 60), upload=Rule(2, 3600), general=Rule(5, 60), per_ip=Rule(1000, 60),
                            login_failures=3, lockout_seconds=900)
    a.state.limiter = Limiter(clock)
    a.state.login_guard = LoginGuard(3, 900, clock)
    return a


def _client(a, ip="10.0.0.1"):
    return TestClient(a, client=(ip, 1234))


def _user(a, ip="10.0.0.1"):
    # Make the account with limits off so sign-up doesn't spend the auth bucket under test.
    a.state.limiter, saved = Limiter(), a.state.limiter
    u = User(_client(a, ip), "Alice")
    a.state.limiter = saved
    return u


# ------------------------------------------------------------ the bucket itself


def test_bucket_allows_n_then_refuses_then_refills(clock):
    lim, rule = Limiter(clock), Rule(3, 60)
    assert [lim.hit("k", rule) for _ in range(3)] == [0, 0, 0]
    wait = lim.hit("k", rule)
    assert 19 < wait <= 20  # one token comes back every 20 seconds
    clock.advance(20)
    assert lim.hit("k", rule) == 0
    assert lim.hit("k", rule) > 0
    clock.advance(600)  # long idle refills only to the cap, not beyond
    assert [lim.hit("k", rule) for _ in range(4)][-1] > 0


def test_keys_are_independent(clock):
    lim, rule = Limiter(clock), Rule(1, 60)
    assert lim.hit("a", rule) == 0 and lim.hit("b", rule) == 0
    assert lim.hit("a", rule) > 0


def test_prune_keeps_memory_bounded(clock, monkeypatch):
    monkeypatch.setattr(Limiter, "MAX_KEYS", 10)
    lim, rule = Limiter(clock), Rule(1, 60)
    for i in range(30):
        lim.hit(f"k{i}", rule)
        lim.hit(f"k{i}", rule)  # refused once, which triggers pruning when over the cap
    assert len(lim.buckets) <= 11


def test_bucket_is_thread_safe(clock):
    lim, rule, ok = Limiter(clock), Rule(100, 60), []
    def worker():
        for _ in range(50):
            ok.append(lim.hit("k", rule) == 0)
    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(ok) == 100


@pytest.mark.parametrize("method,path,kind", [
    ("GET", "/health", None), ("GET", "/ready", None),
    ("POST", "/v1/auth/login", "auth"), ("POST", "/login", "auth"), ("POST", "/signup", "auth"), ("GET", "/login", "general"),
    ("POST", "/token", "oauth"), ("GET", "/authorize", "oauth"), ("POST", "/oauth/consent", "oauth"),
    ("POST", "/v1/projects/abc/files", "upload"), ("POST", "/p/abc/files", "upload"),
    ("GET", "/v1/projects/abc/files/x/content", "general"), ("POST", "/mcp", "general"),
])
def test_classify(method, path, kind):
    assert classify(method, path) == kind


def test_forwarded_for_only_when_trusted():
    h = {"x-forwarded-for": "198.51.100.7, 203.0.113.9"}
    assert client_ip(("10.0.0.1", 1), h, trust_proxy=False) == "10.0.0.1"
    assert client_ip(("10.0.0.1", 1), h, trust_proxy=True) == "203.0.113.9"
    assert client_ip(("10.0.0.1", 1), {"x-forwarded-for": "<script>"}, True) == "10.0.0.1"
    assert client_ip(None, {}, False) == "unknown"


# ------------------------------------------------------------ through the app


def test_login_door_limited_per_ip_with_retry_after(lapp, clock):
    c = _client(lapp)
    body = {"email": "nobody@example.com", "password": "x" * 12}
    codes = [c.post("/v1/auth/login", json=body).status_code for _ in range(4)]
    assert codes[:3] != [429] * 3 and codes[3] == 429
    r = c.post("/v1/auth/login", json=body)
    assert r.json()["code"] == "rate_limited" and int(r.headers["Retry-After"]) >= 1 and r.json()["request_id"]
    other = _client(lapp, "10.0.0.2")  # another IP has its own bucket (new email: the first is now locked)
    assert other.post("/v1/auth/login", json={"email": "other@example.com", "password": "x" * 12}).status_code == 401
    clock.advance(60)
    assert c.post("/v1/auth/login", json={"email": "z@example.com", "password": "x" * 12}).status_code != 429


def test_forged_forwarded_header_does_not_dodge_limit(lapp):
    c = _client(lapp)
    body = {"email": "nobody@example.com", "password": "x" * 12}
    codes = [c.post("/v1/auth/login", json=body, headers={"X-Forwarded-For": f"198.51.100.{i}"}).status_code for i in range(5)]
    assert codes[-1] == 429


def test_health_never_limited(lapp):
    c = _client(lapp)
    assert all(c.get("/health").status_code == 200 for _ in range(50))


def test_general_limit_per_credential_not_shared(lapp, clock):
    alice = _user(lapp)
    bob_client = _client(lapp)
    lapp.state.limiter, saved = Limiter(), lapp.state.limiter
    bob = User(bob_client, "Bob")
    lapp.state.limiter = saved
    codes = [alice.get("/v1/projects").status_code for _ in range(6)]
    assert codes[:5] == [200] * 5 and codes[5] == 429
    assert bob.get("/v1/projects").status_code == 200  # same IP, different credential
    clock.advance(12)
    assert alice.get("/v1/projects").status_code == 200


def test_upload_limit(lapp):
    alice = _user(lapp)
    lapp.state.limiter, saved = Limiter(), lapp.state.limiter
    pid = alice.new_project()
    lapp.state.limiter = saved
    assert alice.upload(pid, "a.txt", b"1", 0).status_code == 201
    assert alice.upload(pid, "b.txt", b"2", 0).status_code == 201
    r = alice.upload(pid, "c.txt", b"3", 0)
    assert r.status_code == 429


def test_per_ip_cap_catches_many_tokens(lapp):
    lapp.state.limits = replace(lapp.state.limits, per_ip=Rule(4, 60), general=Rule(100, 60))
    alice = _user(lapp)
    codes = [alice.client.get("/v1/projects", headers={"Authorization": f"Bearer fake-{i}"}).status_code for i in range(6)]
    assert codes[-1] == 429


# ------------------------------------------------------------ failed-login lockout


def _login(c, email, pw):
    return c.post("/v1/auth/login", json={"email": email, "password": pw})


def test_lockout_same_for_real_and_unknown_emails(lapp, clock):
    alice = _user(lapp)
    lapp.state.limits = replace(lapp.state.limits, auth=Rule(1000, 60))
    c = alice.client
    for email in (alice.email, "ghost@example.com"):
        assert [_login(c, email, "wrong password!").status_code for _ in range(3)] == [401] * 3
    real, ghost = _login(c, alice.email, "wrong password!"), _login(c, "ghost@example.com", "wrong password!")
    assert real.status_code == ghost.status_code == 429
    assert real.json()["message"] == ghost.json()["message"]
    # a correct password is still refused during the lock
    assert _login(c, alice.email, "correct horse battery").status_code == 429
    clock.advance(901)
    assert _login(c, alice.email, "correct horse battery").status_code == 200


def test_success_clears_only_that_email(lapp, clock):
    alice = _user(lapp)
    lapp.state.limits = replace(lapp.state.limits, auth=Rule(1000, 60))
    c = alice.client
    for _ in range(3):
        _login(c, "victim@example.com", "wrong password!")
    assert _login(c, alice.email, "correct horse battery").status_code == 200
    assert _login(c, "victim@example.com", "wrong password!").status_code == 429


def test_failures_below_threshold_reset_on_success(lapp):
    alice = _user(lapp)
    lapp.state.limits = replace(lapp.state.limits, auth=Rule(1000, 60))
    c = alice.client
    for _ in range(2):
        _login(c, alice.email, "wrong password!")
    assert _login(c, alice.email, "correct horse battery").status_code == 200
    for _ in range(2):
        assert _login(c, alice.email, "wrong password!").status_code == 401  # counter started over


def test_email_case_and_spaces_share_one_lock(lapp):
    lapp.state.limits = replace(lapp.state.limits, auth=Rule(1000, 60))
    c = _client(lapp)
    for e in ("Bob@Example.com", " bob@example.com", "BOB@EXAMPLE.COM"):
        _login(c, e, "wrong password!")
    assert _login(c, "bob@example.com", "wrong password!").status_code == 429


def test_web_login_shows_lockout_message(lapp):
    lapp.state.limits = replace(lapp.state.limits, auth=Rule(1000, 60))
    c = _client(lapp)
    c.get("/login")
    csrf = c.cookies.get("relay_csrf")
    for _ in range(4):
        r = c.post("/login", data={"email": "web@example.com", "password": "wrong password!", "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303
    page = c.get(r.headers["location"])
    assert "Too many failed sign-ins" in page.text


# ------------------------------------------------------------ quotas


def test_project_storage_quota_exact_boundary(app, make_user):
    app.state.settings = replace(app.state.settings, project_quota_bytes=100)
    alice = make_user("Alice")
    pid = alice.new_project()
    assert alice.upload(pid, "a.bin", b"a" * 60, 0).status_code == 201
    r = alice.upload(pid, "b.bin", b"b" * 41, 0)  # 101 bytes total
    assert r.status_code == 413 and r.json()["code"] == "quota_exceeded"
    assert r.json()["details"] == {"used_bytes": 60, "quota_bytes": 100}
    files = alice.get(f"/v1/projects/{pid}/state").json()["files"]
    assert [f["name"] for f in files] == ["a.bin"]  # nothing half-stored
    assert alice.upload(pid, "b.bin", b"b" * 40, 0).status_code == 201  # exactly 100 fits
    assert alice.upload(pid, "a.bin", b"a" * 60, 1).status_code == 200  # identical re-upload is free


def test_quota_applies_to_web_upload(app, make_user):
    app.state.settings = replace(app.state.settings, project_quota_bytes=10)
    alice = make_user("Alice")
    pid = alice.new_project()
    c = alice.client
    c.cookies.set("relay_session", alice.token)
    c.get("/")
    csrf = c.cookies.get("relay_csrf")
    r = c.post(f"/p/{pid}/files", files={"file": ("big.bin", b"x" * 11)}, data={"csrf": csrf, "expected_version": "0"}, follow_redirects=True)
    assert "would go over the limit" in r.text


def test_quota_holds_under_concurrent_uploads(app, make_user, server):
    import httpx

    app.state.settings = replace(app.state.settings, project_quota_bytes=100)
    alice = make_user("Alice")
    pid = alice.new_project()
    results = []

    def up(i):
        r = httpx.post(f"{server}/v1/projects/{pid}/files", headers=alice.h,
                       files={"file": (f"f{i}.bin", bytes([i]) * 30)}, data={"expected_version": "0"}, timeout=30)
        results.append(r.status_code)

    ts = [threading.Thread(target=up, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == [201, 201, 201, 413, 413, 413]


def test_project_count_cap(app, make_user):
    app.state.settings = replace(app.state.settings, max_projects_per_user=3)
    alice, bob = make_user("Alice"), make_user("Bob")
    for i in range(3):
        alice.new_project(f"p{i}")
    r = alice.post("/v1/projects", json={"name": "one too many"})
    assert r.status_code == 413 and r.json()["code"] == "quota_exceeded"
    bob.new_project("bob is unaffected")
    # joining someone else's project doesn't count against your own cap
    pid = bob.new_project("shared")
    alice.join(bob.invite(pid))
    assert alice.post("/v1/projects", json={"name": "still capped"}).status_code == 413


def test_project_cap_under_concurrency(app, make_user, server):
    import httpx

    app.state.settings = replace(app.state.settings, max_projects_per_user=2)
    alice = make_user("Alice")
    codes = []
    def mk(i):
        codes.append(httpx.post(f"{server}/v1/projects", headers=alice.h, json={"name": f"p{i}"}, timeout=30).status_code)
    ts = [threading.Thread(target=mk, args=(i,)) for i in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [201, 201, 413, 413, 413]


def test_limits_off_switch(app):
    c = TestClient(app)  # conftest app has RELAY_RATE_LIMITS=false
    body = {"email": "n@example.com", "password": "x" * 12}
    assert all(c.post("/v1/auth/login", json=body).status_code == 401 for _ in range(30))
