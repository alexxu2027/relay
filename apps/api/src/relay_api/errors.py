"""Error envelope {code, message, request_id, details} from docs/spec/04_ENGINEERING_HANDOFF.md."""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details or {}


class Unauthorized(AppError):
    status, code = 401, "unauthorized"


class Forbidden(AppError):
    status, code = 403, "forbidden"


class NotFound(AppError):
    """Also used when the caller may not know whether something exists."""

    status, code = 404, "not_found"


class Conflict(AppError):
    status, code = 409, "conflict"


class TooLarge(AppError):
    status, code = 413, "too_large"


class TooMany(AppError):
    status, code = 429, "rate_limited"

    def __init__(self, message: str, retry_after: int):
        super().__init__(message, {"retry_after": retry_after})
        self.retry_after = retry_after


class Busy(AppError):
    status, code = 503, "busy"


class QuotaExceeded(AppError):
    status, code = 413, "quota_exceeded"


class Invalid(AppError):
    status, code = 422, "invalid"


PROJECT_NOT_FOUND = "Project not found."


# The database refused a value: a number far too large, or a character no text can hold.
UNSTORABLE = "That has a number or character Relay can't store. Nothing was saved."
