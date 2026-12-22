"""Signing in and looking after an account: passwords, two-step sign-in, emailed links (ADR 0029)."""

from __future__ import annotations

import secrets
import time
from datetime import timedelta
from urllib.parse import quote

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import security, totp
from .errors import Forbidden, Invalid, NotFound, TooMany, Unauthorized
from .models import AccountLink, AuthToken, OAuthRefreshToken, User, utcnow

MIN_PASSWORD = 10
# How long each kind of one-time link lasts. "login" is the pause between password and code.
LINK_LIFE = {"login": timedelta(minutes=10), "reset": timedelta(hours=1), "confirm": timedelta(days=2)}
MAX_MAILS_PER_HOUR = 3


class SecondStepNeeded(Unauthorized):
    """The password was right; a code from the authenticator app is still needed."""

    code = "second_step_needed"


class EmailNotConfirmed(Forbidden):
    code = "email_not_confirmed"


# ---------------------------------------------------------------- signing in


def _wait(guard, key: str, what: str) -> None:
    wait = guard.locked_for(key) if guard is not None else 0
    if wait:
        minutes = max(1, -(-int(wait) // 60))
        raise TooMany(f"Too many {what}. Try again in {minutes} minutes.", int(wait) + 1)


def check_password(db: Session, email: str, password: str, guard=None) -> User:
    """guard: an optional LoginGuard. While an email is locked, even a correct password is
    refused, with the same message whether or not the account exists."""
    _wait(guard, email, "failed sign-ins for this email")
    user = db.scalar(select(User).where(User.email == (email or "").strip().lower()))
    # The same work either way, so the time taken doesn't tell which emails have accounts.
    right = security.verify_password(password or "", user.password_hash if user else security.DUMMY_HASH)
    if user is None or not right:
        if guard is not None:
            guard.failed(email)
        raise Unauthorized("Email or password is incorrect.")
    if guard is not None:
        guard.succeeded(email)
    return user


def check_code(db: Session, user: User, code: str, guard=None) -> None:
    """A code from the authenticator app, or one of the recovery codes (which then is used up)."""
    key = f"code:{user.id}"
    _wait(guard, key, "wrong codes")
    # Two sign-ins at the same moment must not both spend the same code.
    user = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    if user.two_step_since is None:
        return
    step = totp.matching_step(user.totp_secret, code, time.time(), user.totp_last_step)
    left = [h for h in user.recovery_codes or [] if h != totp.recovery_hash(code)]
    if step is not None:
        user.totp_last_step = step
    elif len(left) < len(user.recovery_codes or []):
        user.recovery_codes = left
    else:
        if guard is not None:
            guard.failed(key)
        raise Unauthorized("That code isn't right, or it was already used. Wait for the next one and try again.")
    if guard is not None:
        guard.succeeded(key)
    db.flush()


def start_session(db: Session, user: User, days: int) -> tuple[str, AuthToken]:
    raw = security.new_token("session")
    tok = AuthToken(user_id=user.id, token_hash=security.token_hash(raw), kind="session", name="login", expires_at=utcnow() + timedelta(days=days))
    db.add(tok)
    db.flush()
    return raw, tok


def login(db: Session, email: str, password: str, days: int, guard=None, code: str | None = None, mail_on: bool = True) -> tuple[str, AuthToken]:
    """Everything in one go, for programs. The pages ask for the code on a second screen."""
    user = check_password(db, email, password, guard)
    if user.confirm_email and mail_on:  # with email off, nobody could confirm
        raise EmailNotConfirmed("Confirm your email first, with the link we sent you.")
    if user.two_step_since is not None:
        if not code:
            raise SecondStepNeeded("Enter the code from your authenticator app.")
        check_code(db, user, code, guard)
    return start_session(db, user, days)


# ---------------------------------------------------------------- one-time links


def new_link(db: Session, user: User, kind: str) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(AccountLink(user_id=user.id, kind=kind, token_hash=security.token_hash(raw), expires_at=utcnow() + LINK_LIFE[kind]))
    db.flush()
    return raw


def open_link(db: Session, raw: str, kind: str, use: bool = False) -> User:
    link = db.scalar(select(AccountLink).where(AccountLink.token_hash == security.token_hash(raw or ""), AccountLink.kind == kind).with_for_update())
    if link is None or link.used_at is not None or link.expires_at <= utcnow():
        raise NotFound("Sign in again: that took too long." if kind == "login" else "This link has expired or was already used. Ask for a new one.")
    if use:
        link.used_at = utcnow()
    return db.get(User, link.user_id)


def _mailed_lately(db: Session, user: User, kind: str) -> int:
    return db.scalar(select(func.count()).select_from(AccountLink).where(
        AccountLink.user_id == user.id, AccountLink.kind == kind, AccountLink.created_at > utcnow() - timedelta(hours=1)))


# ---------------------------------------------------------------- confirming an email


def ask_to_confirm(db: Session, mailer, base: str, user: User, nxt: str = "/") -> None:
    """Called at sign-up, and again when someone signs in without having confirmed."""
    if not mailer.on or _mailed_lately(db, user, "confirm") >= MAX_MAILS_PER_HOUR:
        return
    user.confirm_email = True
    url = f"{base}/confirm-email?t={new_link(db, user, 'confirm')}&next={quote(nxt, safe='')}"
    mailer.send(user.email, "Confirm your email for Relay",
                f"Hello {user.display_name},\n\nOpen this link to finish creating your Relay account. It works for two days:\n\n{url}\n\n"
                "If you didn't sign up for Relay, ignore this message and nothing will happen.\n")


def confirm_email(db: Session, raw: str) -> User:
    user = open_link(db, raw, "confirm", use=True)
    user.confirm_email, user.email_confirmed_at = False, utcnow()
    return user


# ---------------------------------------------------------------- passwords


def _check_new(password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise Invalid(f"Password must be at least {MIN_PASSWORD} characters.")


def mail_reset(transaction, mailer, base: str, email: str) -> None:
    """Runs apart from the request, so the page answers the same way and just as fast whether or
    not the address has an account."""
    def job():
        with transaction() as db:
            user = db.scalar(select(User).where(User.email == (email or "").strip().lower()))
            if user is None or _mailed_lately(db, user, "reset") >= MAX_MAILS_PER_HOUR:
                return
            to, name, url = user.email, user.display_name, f"{base}/reset?t={new_link(db, user, 'reset')}"
        mailer.deliver(to, "Choose a new Relay password",
                       f"Hello {name},\n\nOpen this link to choose a new password. It works once, for one hour:\n\n{url}\n\n"
                       "If you didn't ask for this, ignore this message. Your password stays the same.\n")

    mailer.run(job)


def _drop_sessions(db: Session, user: User, keep=None) -> None:
    db.execute(update(AuthToken).where(AuthToken.user_id == user.id, AuthToken.kind == "session", AuthToken.revoked_at.is_(None),
                                       AuthToken.id != keep if keep else True).values(revoked_at=utcnow()))


def _spend_links(db: Session, user: User) -> None:
    """Half-finished sign-ins and unused reset links stop working when the password changes."""
    db.execute(update(AccountLink).where(AccountLink.user_id == user.id, AccountLink.kind.in_(["login", "reset"]), AccountLink.used_at.is_(None)).values(used_at=utcnow()))


def reset_password(db: Session, raw: str, password: str, mailer=None, guard=None) -> User:
    """Someone else may have been in the account, so everything that was signed in or connected
    is cut off. Two-step sign-in stays on: the email alone isn't enough to get in."""
    _check_new(password)
    user = open_link(db, raw, "reset", use=True)
    user.password_hash = security.hash_password(password)
    now = utcnow()
    _spend_links(db, user)
    db.execute(update(AuthToken).where(AuthToken.user_id == user.id, AuthToken.revoked_at.is_(None)).values(revoked_at=now))
    db.execute(update(OAuthRefreshToken).where(OAuthRefreshToken.user_id == user.id, OAuthRefreshToken.revoked_at.is_(None)).values(revoked_at=now))
    if guard is not None:
        guard.succeeded(user.email)
    _tell(mailer, user, "Your Relay password was changed", "Your password was changed with a reset link, and everything that was signed in or connected was signed out.")
    return user


def change_password(db: Session, actor, current: str, password: str, mailer=None, guard=None) -> None:
    user = check_password(db, actor.user.email, current, guard)
    _check_new(password)
    user.password_hash = security.hash_password(password)
    _drop_sessions(db, user, keep=actor.token.id)
    _spend_links(db, user)
    _tell(mailer, user, "Your Relay password was changed", "Your password was changed on your account page.")


def _tell(mailer, user: User, subject: str, what: str) -> None:
    if mailer is not None:
        mailer.send(user.email, subject, f"Hello {user.display_name},\n\n{what}\n\nIf this wasn't you, reset your password from the sign-in page now.\n")


# ---------------------------------------------------------------- two-step sign-in


def begin_two_step(db: Session, actor, password: str, guard=None) -> None:
    user = check_password(db, actor.user.email, password, guard)
    if user.two_step_since is not None:
        raise Invalid("Two-step sign-in is already on.")
    user.totp_secret = totp.new_secret()


def finish_two_step(db: Session, actor, code: str, guard=None) -> list[str]:
    """Only after a correct code, so nobody locks themselves out with an app that isn't set up."""
    key = f"code:{actor.user.id}"
    _wait(guard, key, "wrong codes")
    user = db.scalar(select(User).where(User.id == actor.user.id).with_for_update().execution_options(populate_existing=True))
    if user.two_step_since is not None or not user.totp_secret:
        raise Invalid("Start again from your account page.")
    step = totp.matching_step(user.totp_secret, code, time.time(), None)
    if step is None:
        if guard is not None:
            guard.failed(key)
        raise Invalid("That code isn't right. Check that the time on your phone is correct, and try the next code.")
    user.totp_last_step, user.two_step_since = step, utcnow()
    _drop_sessions(db, user, keep=actor.token.id)
    return _new_codes(user)


def _new_codes(user: User) -> list[str]:
    codes = totp.new_recovery_codes()
    user.recovery_codes = [totp.recovery_hash(c) for c in codes]
    return codes


def _both_steps(db: Session, actor, password: str, code: str, guard) -> User:
    user = check_password(db, actor.user.email, password, guard)
    if user.two_step_since is None:
        raise Invalid("Two-step sign-in is off.")
    check_code(db, user, code, guard)
    return user


def replace_codes(db: Session, actor, password: str, code: str, guard=None) -> list[str]:
    return _new_codes(_both_steps(db, actor, password, code, guard))


def turn_off_two_step(db: Session, actor, password: str, code: str, mailer=None, guard=None) -> None:
    user = _both_steps(db, actor, password, code, guard)
    clear_two_step(user)
    _tell(mailer, user, "Two-step sign-in was turned off", "Two-step sign-in was turned off for your Relay account.")


def clear_two_step(user: User) -> None:
    user.totp_secret = user.two_step_since = user.totp_last_step = user.recovery_codes = None


