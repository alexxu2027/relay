"""Codes from an authenticator app (RFC 6238: SHA-1, 6 digits, 30 seconds) and recovery codes.
Standard library only, like the rest of the sign-in code (ADR 0015)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
from urllib.parse import quote, urlencode

STEP = 30
WINDOW = 1  # also accept the code just before and just after, for clocks that are a little off
RECOVERY_CODES = 10
_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no letters that look like digits


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[at:at + 4])[0] & 0x7FFFFFFF) % 10**6:06d}"


def matching_step(secret: str, code: str, now: float, last_step: int | None) -> int | None:
    """The time step a code belongs to, or None. A step at or before the last one used is
    refused, so a code someone saw being typed can't be used again."""
    code = re.sub(r"\s", "", code or "")
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    current, found = int(now // STEP), None
    for step in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(code_at(secret, step), code) and (last_step is None or step > last_step):
            found = step
    return found


def uri(secret: str, email: str) -> str:
    """What the QR code says. Long emails are shortened so the code stays easy to scan."""
    while len(quote(email, safe="@")) > 60:
        email = email[:-1]
    return f"otpauth://totp/{quote('Relay:' + email, safe=':@')}?{urlencode({'secret': secret, 'issuer': 'Relay'})}"


def new_recovery_codes() -> list[str]:
    return ["-".join("".join(secrets.choice(_ALPHABET) for _ in range(4)) for _ in range(4)) for _ in range(RECOVERY_CODES)]


def recovery_hash(code: str) -> str:
    return hashlib.sha256(re.sub(r"[\s-]", "", code or "").lower().encode()).hexdigest()
