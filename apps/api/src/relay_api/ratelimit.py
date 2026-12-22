"""Rate limits (S3). In-memory token buckets, so limits are per app process. Running several
processes would need a shared store (Redis or Postgres); the Limiter interface allows that.

Who is "the caller":
- Login, sign-up and OAuth doors: the client IP, always (there's no credential yet).
- Everything else: the credential (session cookie or bearer token) when one is sent, else
  the IP. A second, looser limit per IP caps someone who mints many tokens.
- The IP comes from the socket. X-Forwarded-For is trusted only when RELAY_TRUST_PROXY=true
  (behind a tunnel or load balancer), and then only its first entry.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

EXEMPT = {"/health", "/ready"}
AUTH_PATHS = {"/v1/auth/login", "/v1/auth/signup", "/login", "/signup", "/login/code", "/forgot", "/reset", "/confirm-email"}
OAUTH_PATHS = {"/register", "/authorize", "/token", "/revoke", "/oauth/consent"}
UPLOAD_RE = re.compile(r"^((/v1/projects|/p)/[^/]+/files/?|/ul/[^/]+)$")


@dataclass(frozen=True)
class Rule:
    limit: int
    window: float  # seconds


@dataclass(frozen=True)
class Limits:
    auth: Rule = Rule(10, 60)
    oauth: Rule = Rule(30, 60)
    upload: Rule = Rule(60, 3600)
    general: Rule = Rule(300, 60)
    per_ip: Rule = Rule(1200, 60)
    login_failures: int = 5
    lockout_seconds: float = 15 * 60


class Limiter:
    """Token buckets: each key holds up to `limit` tokens, refilled evenly over `window`."""

    MAX_KEYS = 100_000

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens, last time)

    def hit(self, key: str, rule: Rule) -> float:
        """Spend one token. Returns 0 if allowed, else the seconds until one is available."""
        now = self.clock()
        rate = rule.limit / rule.window
        with self.lock:
            tokens, last = self.buckets.get(key, (float(rule.limit), now))
            tokens = min(float(rule.limit), tokens + (now - last) * rate)
            if tokens >= 1:
                self.buckets[key] = (tokens - 1, now)
                return 0.0
            self.buckets[key] = (tokens, now)
            if len(self.buckets) > self.MAX_KEYS:
                self._prune(now, rate)
            return (1 - tokens) / rate

    def _prune(self, now: float, rate: float) -> None:
        # Drop the oldest half; a dropped key just starts again with a full bucket.
        for k, _ in sorted(self.buckets.items(), key=lambda kv: kv[1][1])[: len(self.buckets) // 2]:
            del self.buckets[k]


class LoginGuard:
    """Locks an email after N failed sign-ins in a row, for a fixed time. Unknown emails are
    counted the same way, so the lock reveals nothing about which emails have accounts.
    A correct password during the lock is still refused. Success clears only that email."""

    def __init__(self, failures: int, seconds: float, clock: Callable[[], float] = time.monotonic):
        self.max_failures = failures
        self.seconds = seconds
        self.clock = clock
        self.lock = threading.Lock()
        self.state: dict[str, tuple[int, float]] = {}  # email -> (failures, locked_until)

    @staticmethod
    def _key(email: str) -> str:
        return hashlib.sha256((email or "").strip().lower().encode()).hexdigest()

    def locked_for(self, email: str) -> float:
        with self.lock:
            fails, until = self.state.get(self._key(email), (0, 0.0))
            return max(0.0, until - self.clock())

    def failed(self, email: str) -> None:
        k = self._key(email)
        with self.lock:
            fails, until = self.state.get(k, (0, 0.0))
            now = self.clock()
            if until and until <= now:
                fails = 0  # previous lock expired; start counting again
            fails += 1
            until = now + self.seconds if fails >= self.max_failures else 0.0
            self.state[k] = (fails, until)
            if len(self.state) > Limiter.MAX_KEYS:
                for key in [key for key, (_, u) in self.state.items() if u <= now][: len(self.state) // 2]:
                    del self.state[key]

    def succeeded(self, email: str) -> None:
        with self.lock:
            self.state.pop(self._key(email), None)


def client_ip(scope_client, headers, trust_proxy: bool) -> str:
    if trust_proxy:
        fwd = headers.get("x-forwarded-for", "")
        # The proxy adds the address it saw at the end; anything before that came from the visitor
        # and can be made up. This assumes exactly one proxy in front of the app.
        last = fwd.split(",")[-1].strip()
        if last and len(last) <= 64 and re.fullmatch(r"[0-9A-Fa-f:.]+", last):
            return last
    return scope_client[0] if scope_client else "unknown"


def credential_key(headers, cookies, cookie_name: str) -> str | None:
    auth = headers.get("authorization", "")
    raw = auth[7:].strip() if auth.lower().startswith("bearer ") else cookies.get(cookie_name)
    return "cred:" + hashlib.sha256(raw.encode()).hexdigest()[:32] if raw else None


def classify(method: str, path: str) -> str | None:
    if path in EXEMPT:
        return None
    if method == "POST" and (path in AUTH_PATHS or path.startswith("/account/")):
        return "auth"
    if path in OAUTH_PATHS:
        return "oauth"
    if method == "POST" and UPLOAD_RE.match(path):
        return "upload"
    return "general"


def retry_after(seconds: float) -> int:
    return max(1, math.ceil(seconds))
