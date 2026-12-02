"""Monitoring basics (S5): request logs, error records and simple counters.

Request logs carry the method, the path without its query string, status, duration,
request id and user id. They never carry headers, cookies, query strings or bodies, so
tokens and file contents can't leak into logs.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from datetime import datetime, timezone

REQUEST_LOG = logging.getLogger("relay.request")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            out.update(extra)
        if record.exc_info:
            out["trace"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict) and record.name != REQUEST_LOG.name:
            line += " " + " ".join(f"{k}={v}" for k, v in extra.items())
        return line


def configure_logging(fmt: str) -> None:
    """Attach one handler to the 'relay' logger. Safe to call more than once."""
    root = logging.getLogger("relay")
    for h in list(root.handlers):
        if getattr(h, "_relay", False):
            root.removeHandler(h)
    h = logging.StreamHandler(sys.stderr)
    h._relay = True  # type: ignore[attr-defined]
    h.setFormatter(JsonFormatter() if fmt == "json" else TextFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(h)
    root.setLevel(logging.INFO)
    root.propagate = fmt != "json"  # json goes only to our handler; text also reaches pytest/uvicorn


class Stats:
    """Counters for /v1/admin/stats. No user data."""

    def __init__(self):
        self.started = time.time()
        self.lock = threading.Lock()
        self.by_class = {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
        self.rate_limited = 0
        self.errors = 0

    def record(self, status: int) -> None:
        with self.lock:
            key = f"{status // 100}xx"
            if key in self.by_class:
                self.by_class[key] += 1
            if status == 429:
                self.rate_limited += 1
            if status >= 500:
                self.errors += 1

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "uptime_seconds": int(time.time() - self.started),
                "requests": dict(self.by_class),
                "rate_limited": self.rate_limited,
                "server_errors": self.errors,
            }


def log_request(request, status: int, started: float) -> None:
    fields = {
        "request_id": getattr(request.state, "request_id", None),
        "method": request.method,
        "path": request.url.path,
        "status": status,
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "user_id": getattr(request.state, "user_id", None),
    }
    REQUEST_LOG.info("%s %s %s", request.method, request.url.path, status, extra={"fields": fields})
