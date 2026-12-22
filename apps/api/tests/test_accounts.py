"""Two-step sign-in, password reset, confirmed emails (ADR 0029)."""

import re
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from relay_api import accounts, admin, mailer, qr, ratelimit, totp
from relay_api.config import load_settings
from relay_api.main import create_app
from relay_api.models import AccountLink, AuthToken, OAuthClient, OAuthRefreshToken, User, utcnow

PW = "correct horse battery"


class Browser:
    """One person's browser: keeps cookies, sends the form's hidden csrf value."""

    def __init__(self, app):
        self.c = TestClient(app, follow_redirects=False, headers={"accept": "text/html"})
        self.c.get("/login")

    def get(self, url):
        return self.c.get(url)

    def post(self, url, **data):
        return self.c.post(url, data={"csrf": self.c.cookies.get("relay_csrf"), **data})

    def signup(self, email="ann@example.com", name="Ann", **kw):
        return self.post("/signup", email=email, password=PW, display_name=name, **kw)

    def login(self, email="ann@example.com", password=PW, **kw):
        return self.post("/login", email=email, password=password, **kw)

    @property
    def inside(self):
        return self.get("/account").status_code == 200


def person(app, email="ann@example.com"):
    with app.state.transaction() as db:
        u = db.scalar(select(User).where(User.email == email))
        db.expunge(u)
        return u


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1_800_000_000.0)
    monkeypatch.setattr(accounts.time, "time", lambda: now.t)
    return now


def turn_on(app, b, clock):
    assert b.post("/account/two-step/start", password=PW).headers["location"] == "/account/two-step"
    page = b.get("/account/two-step").text
    secret = person(app).totp_secret
    assert "<svg" in page and secret in page.replace(" ", "")
    r = b.post("/account/two-step/finish", code=totp.code_at(secret, int(clock.t // 30)))
    assert r.status_code == 200, r.headers
    codes = re.search(r'id="codes">([^<]+)<', r.text)[1].split()
    clock.t += 30
    return secret, codes


def now_code(secret, clock):
    return totp.code_at(secret, int(clock.t // 30))


@pytest.fixture
def mail_app(app, engine, tmp_path):
    a = create_app(replace(app.state.settings, mail="file", mail_dir=str(tmp_path / "mail"), base_url="http://localhost"), engine=engine)
    a.state.box = tmp_path / "mail"
    return a


def mails(app):
    return [p.read_text(encoding="utf-8") for p in sorted(app.state.box.glob("*.txt"))] if app.state.box.exists() else []


def link(text):
    return re.search(r"http://localhost(\S+)", text)[1]


# ---------------------------------------------------------------- the codes themselves


def test_codes_match_the_published_examples():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # RFC 6238, appendix B (last 6 digits)
    for at, code in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert totp.code_at(secret, at // 30) == code


def test_a_code_works_a_little_early_or_late_but_only_once():
    s, step = totp.new_secret(), 1000
    now = step * 30 + 5
    for near in (step - 1, step, step + 1):
        assert totp.matching_step(s, totp.code_at(s, near), now, None) == near
    assert totp.matching_step(s, totp.code_at(s, step - 3), now, None) is None
    assert totp.matching_step(s, totp.code_at(s, step), now, step) is None
    assert totp.matching_step(s, " ".join(totp.code_at(s, step)), now, None) == step
    for junk in ("", "abcdef", "12345", "١٢٣٤٥٦"):
        assert totp.matching_step(s, junk, now, None) is None


def test_qr_code_shape():
    m = qr.matrix("otpauth://totp/Relay:a@b.co?secret=ABC&issuer=Relay")
    assert len(m) == len(m[0]) == 33  # every size was also read back with OpenCV on 2026-12-22
    assert m[0][:7] == [1] * 7 and m[1][:7] == [1, 0, 0, 0, 0, 0, 1]
    with pytest.raises(ValueError):
        qr.matrix("x" * 214)
    qr.svg(totp.uri(totp.new_secret(), "é" * 300 + "@example.com"))  # the longest email still fits


# ---------------------------------------------------------------- two-step sign-in


def test_two_step_from_setup_to_sign_in(app, clock):
    b, other = Browser(app), Browser(app)
    b.signup()
    other.login()
    assert other.inside
    secret, codes = turn_on(app, b, clock)
    assert len(codes) == 10 and b.inside and not other.inside  # other devices are signed out
    assert codes[0] not in str(person(app).recovery_codes)  # only hashes are kept
    assert b.get("/account/two-step").headers["location"] == "/account"  # the key is never shown again

    r = other.login(next="/w/abc")
    assert r.headers["location"] == "/login/code?next=/w/abc" and "relay_session" not in r.headers.get("set-cookie", "")
    assert not other.inside
    assert "err=" in other.post("/login/code", code="000000").headers["location"] and not other.inside
    r = other.post("/login/code", code=now_code(secret, clock), next="/w/abc")
    assert r.headers["location"] == "/w/abc" and other.inside

    third = Browser(app)
    third.login()
    assert "err=" in third.post("/login/code", code=now_code(secret, clock)).headers["location"]  # already used
    clock.t += 30
    third.post("/login/code", code=now_code(secret, clock))
    assert third.inside


def test_a_recovery_code_works_once_however_it_is_typed(app, clock):
    b = Browser(app)
    b.signup()
    _, codes = turn_on(app, b, clock)
    for expect in (True, False):
        c = Browser(app)
        c.login()
        c.post("/login/code", code=codes[3].upper().replace("-", " "))
        assert c.inside is expect
    assert "9 recovery codes left" in b.get("/account").text


def test_the_code_page_needs_the_password_first(app, clock):
    b = Browser(app)
    b.signup()
    secret, _ = turn_on(app, b, clock)
    c = Browser(app)
    assert c.get("/login/code").headers["location"].startswith("/login?")
    assert c.post("/login/code", code=now_code(secret, clock)).headers["location"].startswith("/login?")
    c.login()
    raw = c.c.cookies.get("relay_login")
    c.post("/login/code", code=now_code(secret, clock))
    assert c.inside
    # The pause between password and code can be used once, and not after ten minutes.
    clock.t += 30
    d = Browser(app)
    d.c.cookies.set("relay_login", raw)
    d.post("/login/code", code=now_code(secret, clock))
    assert not d.inside
    e = Browser(app)
    e.login()
    with app.state.transaction() as db:
        db.execute(update(AccountLink).values(expires_at=utcnow()))
    e.post("/login/code", code=now_code(secret, clock))
    assert not e.inside


def test_wrong_codes_lock_after_five_even_for_a_right_one(app, clock):
    app.state.login_guard = ratelimit.LoginGuard(5, 900)
    b = Browser(app)
    b.signup()
    secret, _ = turn_on(app, b, clock)
    c = Browser(app)
    c.login()
    for _ in range(5):
        c.post("/login/code", code="000000")
    assert "Too%20many" in c.post("/login/code", code=now_code(secret, clock)).headers["location"] and not c.inside
    c.login()  # typing the password again doesn't reset the count
    c.post("/login/code", code=now_code(secret, clock))
    assert not c.inside


def test_programs_need_the_code_too(app, client, clock):
    b = Browser(app)
    b.signup()
    secret, _ = turn_on(app, b, clock)
    body = {"email": "ann@example.com", "password": PW}
    r = client.post("/v1/auth/login", json=body)
    assert (r.status_code, r.json()["code"]) == (401, "second_step_needed") and "token" not in r.json()
    assert client.post("/v1/auth/login", json=body | {"password": "wrong wrong wrong"}).json()["code"] == "unauthorized"
    assert client.post("/v1/auth/login", json=body | {"code": "000000"}).status_code == 401
    assert client.post("/v1/auth/login", json=body | {"code": now_code(secret, clock)}).status_code == 200


def test_changing_two_step_needs_password_and_code(app, clock):
    b = Browser(app)
    b.signup()
    assert "err=" in b.post("/account/two-step/start", password="not it at all").headers["location"]
    assert person(app).totp_secret is None
    secret, codes = turn_on(app, b, clock)
    for data in ({"password": PW, "code": "000000"}, {"password": "not it at all", "code": now_code(secret, clock)}):
        assert "err=" in b.post("/account/two-step/off", **data).headers["location"]
        assert "err=" in b.post("/account/two-step/codes", **data).headers["location"]
    new = b.post("/account/two-step/codes", password=PW, code=now_code(secret, clock))
    assert codes[0] not in new.text and len(re.search(r'id="codes">([^<]+)<', new.text)[1].split()) == 10
    clock.t += 30
    b.post("/account/two-step/off", password=PW, code=now_code(secret, clock))
    u = person(app)
    assert u.two_step_since is u.totp_secret is u.recovery_codes is None
    c = Browser(app)
    c.login()
    assert c.inside


def test_starting_setup_without_finishing_locks_nobody_out(app):
    b = Browser(app)
    b.signup()
    b.post("/account/two-step/start", password=PW)
    assert "err=" in b.post("/account/two-step/finish", code="000000").headers["location"]
    c = Browser(app)
    c.login()
    assert c.inside


def test_account_pages_need_a_sign_in_and_the_hidden_form_value(app):
    b = Browser(app)
    for url in ("/account", "/account/two-step"):
        assert b.get(url).headers["location"].startswith("/login")
    for url in ("start", "finish", "codes", "off"):
        assert b.post(f"/account/two-step/{url}", password=PW, code="1").headers["location"].startswith("/login")
    b.signup()
    b.c.post("/account/two-step/start", data={"password": PW, "csrf": "made up"})
    b.c.post("/account/password", data={"password": PW, "new_password": "another long one", "csrf": "made up"})
    assert person(app).totp_secret is None
    c = Browser(app)
    c.login()
    assert c.inside


# ---------------------------------------------------------------- passwords


def test_change_password_signs_out_other_devices(app):
    b, other = Browser(app), Browser(app)
    b.signup()
    other.login()
    assert "err=" in b.post("/account/password", password="not it at all", new_password="another long one").headers["location"]
    assert "err=" in b.post("/account/password", password=PW, new_password="short").headers["location"]
    assert other.inside
    b.post("/account/password", password=PW, new_password="another long one")
    assert b.inside and not other.inside
    other.login()
    assert not other.inside
    other.login(password="another long one")
    assert other.inside


def test_reset_by_email_cuts_everything_off(mail_app, clock):
    b = Browser(mail_app)
    b.signup()
    b.get(link(mails(mail_app)[0]))
    b.post("/confirm-email", t=link(mails(mail_app)[0]).split("t=")[1].split("&")[0])
    b.login()
    secret, _ = turn_on(mail_app, b, clock)
    pid = b.post("/projects", name="Pitch").headers["location"].split("/p/")[1].split("?")[0]
    with mail_app.state.transaction() as db:
        u = db.scalar(select(User))
        tok = AuthToken(user_id=u.id, token_hash="a" * 64, kind="access", project_id=pid, expires_at=utcnow().replace(year=2099))
        db.add_all([tok, OAuthClient(client_id="c", info={})])
        db.flush()
        db.add(OAuthRefreshToken(token_hash="b" * 64, client_id="c", user_id=u.id, project_id=pid, access_token_id=tok.id, expires_at=tok.expires_at, can_write=False))

    c = Browser(mail_app)
    known, unknown = c.post("/forgot", email="ANN@example.com "), c.post("/forgot", email="nobody@example.com")
    strip = lambda r: re.sub(r'(nonce|value)="[^"]*"', "", r.text)  # noqa: E731
    assert known.status_code == 200 and strip(known) == strip(unknown)
    got = [m for m in mails(mail_app) if "new Relay password" in m]
    assert len(got) == 1 and "To: ann@example.com" in got[0]
    url = link(got[0])
    t = url.split("t=")[1]
    assert c.get(url).status_code == 200 and c.get(url).status_code == 200  # looking at it doesn't use it up
    assert "err=" in c.post("/reset", t=t, password="short").headers["location"]
    assert b.inside
    assert c.post("/reset", t=t, password="a brand new password").headers["location"].startswith("/login")
    assert not b.inside
    with mail_app.state.transaction() as db:
        assert db.scalars(select(AuthToken).where(AuthToken.revoked_at.is_(None))).all() == []
        assert db.scalar(select(OAuthRefreshToken)).revoked_at is not None
    assert "err=" in c.post("/reset", t=t, password="yet another password").headers["location"]  # once
    assert "was changed" in mails(mail_app)[-1]
    c.login(password="a brand new password")
    assert not c.inside  # the email alone isn't enough: two-step is still on
    clock.t += 30
    c.post("/login/code", code=now_code(secret, clock))
    assert c.inside


def test_reset_mails_are_limited_and_old_links_expire(mail_app):
    b = Browser(mail_app)
    b.signup()
    for _ in range(6):
        b.post("/forgot", email="ann@example.com")
    got = [link(m).split("t=")[1] for m in mails(mail_app) if "new Relay password" in m]
    assert len(got) == accounts.MAX_MAILS_PER_HOUR
    assert b.post("/reset", t=got[0], password="a brand new password").headers["location"].startswith("/login?msg")
    assert b.get(f"/reset?t={got[1]}").status_code == 404  # the others stopped working
    assert b.get("/reset?t=" + "x" * 43).status_code == 404 and b.get("/reset").status_code == 404


def test_without_email_the_operator_makes_the_link(app, capsys, monkeypatch):
    b = Browser(app)
    b.signup()
    assert "Ask the person who runs it" in b.get("/forgot").text
    b.post("/forgot", email="ann@example.com")
    monkeypatch.setattr(admin, "_factory", lambda: (app.state.settings, app.state.session_factory))
    assert admin.main(["reset-link", "--email", "nobody@example.com"]) == 1
    assert admin.main(["reset-link", "--email", "Ann@example.com", "--address", "https://relay.example/"]) == 0
    t = re.search(r"https://relay\.example/reset\?t=(\S+)", capsys.readouterr().out)[1]
    b.post("/reset", t=t, password="a brand new password")
    b.login(password="a brand new password")
    assert b.inside


def test_operator_can_turn_two_step_off_for_someone_locked_out(app, clock, monkeypatch):
    b = Browser(app)
    b.signup()
    turn_on(app, b, clock)
    monkeypatch.setattr(admin, "_factory", lambda: (app.state.settings, app.state.session_factory))
    assert admin.main(["two-step-off", "--email", "nobody@example.com"]) == 1
    assert admin.main(["two-step-off", "--email", "ann@example.com"]) == 0
    c = Browser(app)
    c.login()
    assert c.inside


# ---------------------------------------------------------------- confirming an email


def test_new_accounts_confirm_their_email_and_keep_their_invite(mail_app):
    b = Browser(mail_app)
    r = b.signup(next="/invite/abc")
    assert r.headers["location"] == "/confirm-email?next=/invite/abc" and not b.inside
    r = b.login(next="/invite/abc")  # signing in early sends the link again
    assert r.headers["location"].startswith("/confirm-email") and not b.inside
    assert len(mails(mail_app)) == 2
    phone = Browser(mail_app)  # the link can be opened on another device
    url = link(mails(mail_app)[0])
    assert "Yes, this is my email" in phone.get(url).text and person(mail_app).confirm_email  # opening isn't confirming
    r = phone.post("/confirm-email", t=url.split("t=")[1].split("&")[0], next="/invite/abc")
    assert r.headers["location"].startswith("/login?next=/invite/abc")
    assert person(mail_app).email_confirmed_at is not None
    assert b.login(next="/invite/abc").headers["location"] == "/invite/abc" and b.inside


def test_programs_wait_for_the_confirmation_too(mail_app):
    c = TestClient(mail_app)
    r = c.post("/v1/auth/signup", json={"email": "bo@example.com", "password": PW, "display_name": "Bo"})
    assert r.json()["confirm_email"] is True
    r = c.post("/v1/auth/login", json={"email": "bo@example.com", "password": PW})
    assert (r.status_code, r.json()["code"]) == (403, "email_not_confirmed")


def test_nobody_is_stuck_when_email_is_off(app, mail_app):
    old = Browser(app)
    old.signup("old@example.com")
    b = Browser(mail_app)
    b.login("old@example.com")
    assert b.inside  # accounts from before are never asked
    b2 = Browser(mail_app)
    b2.signup("new@example.com")
    assert not b2.inside
    c = Browser(app)  # email was turned off again
    c.login("new@example.com")
    assert c.inside


# ---------------------------------------------------------------- the mail service


def test_smtp_is_encrypted_and_errors_stay_quiet(app, monkeypatch, caplog):
    did = []

    class Server:
        def __init__(self, host, port, timeout, context=None):
            did.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def starttls(self, context):
            assert context.verify_mode.name == "CERT_REQUIRED"
            did.append("tls")

        def login(self, user, password):
            did.append((user, password))

        def send_message(self, m):
            did.append((m["To"], m["From"], m["Subject"], m.get_content()))

    monkeypatch.setattr(mailer.smtplib, "SMTP", Server)
    s = replace(app.state.settings, mail="smtp", smtp_host="mail.example", smtp_user="u", smtp_password="p-secret", mail_from="Relay <r@example.com>")
    assert "p-secret" not in repr(s)
    m = mailer.Mailer(s)
    m.send("ann@example.com", "Hi", "Text")
    deadline = time.time() + 5
    while len(did) < 4 and time.time() < deadline:
        time.sleep(0.01)
    assert did == [("mail.example", 587), "tls", ("u", "p-secret"), ("ann@example.com", "Relay <r@example.com>", "Hi", "Text\n")]
    m._safely(lambda: m.deliver("ann@example.com\nBcc: x@example.com", "Hi", "private text"))
    assert "ValueError" in caplog.text and "private" not in caplog.text and "ann@" not in caplog.text


def test_mail_settings_are_checked(monkeypatch):
    for env in ({"RELAY_MAIL": "smpt"}, {"RELAY_MAIL": "smtp"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        with pytest.raises(ValueError):
            load_settings()


def test_every_sign_in_door_is_counted():
    for path in ("/login", "/login/code", "/forgot", "/reset", "/confirm-email", "/account/password", "/account/two-step/off"):
        assert ratelimit.classify("POST", path) == "auth"
