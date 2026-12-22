"""Housekeeping: delete expired and dead rows (S2, ISSUES U8).

`cleanup` deletes only short-lived credentials and markers. Users, projects, file versions, log
items, events and receipts are never touched by it; only what a person put in the trash is removed,
after 30 days, by `lifecycle.purge`, which the hourly timer runs next. Each rule keeps a grace period so recent
history stays visible for debugging. `now` is passed in so tests control time.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, exists, func, or_, select
from sqlalchemy.orm import Session

from .models import (
    AccountLink,
    AuthToken,
    EditingClaim,
    IdempotencyRecord,
    Invite,
    OAuthCode,
    OAuthPending,
    OAuthRefreshToken,
    WorkspaceInvite,
    utcnow,
)

log = logging.getLogger("relay.maintenance")

CODE_GRACE = timedelta(days=1)
TOKEN_GRACE = timedelta(days=7)
INVITE_GRACE = timedelta(days=30)
IDEMPOTENCY_KEEP = timedelta(days=30)


def _rules(now: datetime):
    """(name, model, where-clause). A row is deleted only if the clause is strictly true."""
    live_refresh = exists().where(
        OAuthRefreshToken.access_token_id == AuthToken.id,
        OAuthRefreshToken.revoked_at.is_(None),
        OAuthRefreshToken.expires_at > now,
    )
    return [
        ("oauth_pending", OAuthPending, OAuthPending.expires_at < now),
        ("account_links", AccountLink, AccountLink.expires_at < now - CODE_GRACE),
        (
            "oauth_codes",
            OAuthCode,
            or_(OAuthCode.expires_at < now - CODE_GRACE, OAuthCode.used_at < now - CODE_GRACE),
        ),
        (
            "oauth_refresh_tokens",
            OAuthRefreshToken,
            or_(OAuthRefreshToken.expires_at < now - TOKEN_GRACE, OAuthRefreshToken.revoked_at < now - TOKEN_GRACE),
        ),
        (
            "auth_tokens",
            AuthToken,
            and_(
                or_(AuthToken.expires_at < now - TOKEN_GRACE, AuthToken.revoked_at < now - TOKEN_GRACE),
                ~live_refresh,
            ),
        ),
        ("invites", Invite, or_(Invite.expires_at < now - INVITE_GRACE, Invite.used_at < now - INVITE_GRACE)),
        (
            "workspace_invites",
            WorkspaceInvite,
            or_(WorkspaceInvite.expires_at < now - INVITE_GRACE, WorkspaceInvite.used_at < now - INVITE_GRACE),
        ),
        ("editing_claims", EditingClaim, EditingClaim.expires_at < now),
        ("idempotency_keys", IdempotencyRecord, IdempotencyRecord.created_at < now - IDEMPOTENCY_KEEP),
    ]


def cleanup(db: Session, now: datetime | None = None, dry_run: bool = False) -> dict[str, int]:
    """Returns the number of rows deleted (or that would be, on a dry run) per table.
    Refresh tokens go before access tokens so a dead chain is removed in one pass."""
    now = now or utcnow()
    counts: dict[str, int] = {}
    for name, model, where in _rules(now):
        if dry_run:
            counts[name] = db.scalar(select(func.count()).select_from(model).where(where)) or 0
        else:
            counts[name] = db.execute(delete(model).where(where).execution_options(synchronize_session=False)).rowcount or 0
    return counts


class CleanupTimer:
    """Runs cleanup every `minutes` in a daemon thread. Failures are logged, never raised."""

    def __init__(self, transaction, minutes: int, storage=None):
        self.transaction = transaction
        self.storage = storage
        self.interval = minutes * 60
        self.stop_event = threading.Event()
        self.last_result: dict | None = None
        self.thread: threading.Thread | None = None

    def run_once(self) -> dict | None:
        try:
            with self.transaction() as db:
                counts = cleanup(db)
            if self.storage is not None:
                from .lifecycle import purge

                counts |= purge(self.transaction, self.storage)
            self.last_result = {"at": utcnow().isoformat(), "deleted": counts, "ok": True}
            if any(counts.values()):
                log.info("cleanup deleted %s", counts)
        except Exception as exc:  # keep the app alive
            self.last_result = {"at": utcnow().isoformat(), "ok": False, "error": type(exc).__name__}
            log.exception("cleanup failed")
        return self.last_result

    def start(self) -> None:
        if self.interval <= 0 or self.thread is not None:
            return

        def loop():
            while not self.stop_event.wait(self.interval):
                self.run_once()

        self.thread = threading.Thread(target=loop, name="relay-cleanup", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
