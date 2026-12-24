"""Reads uploaded files through `relay_artifacts.worker`, a separate process with little power
(ADR 0030). The functions have the same names and results as the ones in relay_artifacts.

A process is used for one piece of work (`batch`), which only touches one project's files, and is
then ended, so a file can't affect how another project's files are read. The next process is
started ahead of time, because starting Python and its libraries takes about a second.

Nothing the process says is trusted: it answers in JSON, and every value is checked on arrival.
"""

from __future__ import annotations

import atexit
import base64
import json
import logging
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import relay_artifacts
from relay_artifacts import Cell, DocBlock, Picture, UnsupportedFile, WorkbookCells
from relay_artifacts.safety import UnsafeFile
from relay_artifacts.worker import unpack

from .errors import Busy

log = logging.getLogger("relay.reader")

SECONDS = 60  # for one file
START_SECONDS = 60
AT_ONCE = 4
MAX_REPLY = 400 * 1024 * 1024
MODES = ("process", "inline")

_mode = "process"
_slots = threading.BoundedSemaphore(AT_ONCE)
_current: ContextVar[list | None] = ContextVar("relay_reader", default=None)


class UnreadableFile(Exception):
    """The file couldn't be read. The reason is in the log, not shown to people."""


def configure(mode: str) -> None:
    global _mode
    if mode not in MODES:
        raise ValueError(f"RELAY_READER must be one of {MODES}.")
    _mode = mode


def warm_up() -> None:
    """Called when Relay starts, so the first upload doesn't wait for a process either."""
    if _mode == "process":
        _spare.refill()


class _Worker:
    def __init__(self):
        # A bare environment: Relay's settings hold passwords, and the reader needs none of them.
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "LANG", "LD_LIBRARY_PATH") if k in os.environ}
        self.p = subprocess.Popen(
            [sys.executable, "-I", "-B", "-X", "utf8", "-m", "relay_artifacts.worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, cwd=Path(sys.executable).parent, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.ready = False

    def _line(self, seconds: float) -> dict:
        timed_out = threading.Event()

        def stop():
            timed_out.set()
            self.p.kill()

        timer = threading.Timer(seconds, stop)
        timer.start()
        try:
            line = self.p.stdout.readline(MAX_REPLY)
        finally:
            timer.cancel()
        if not line.endswith(b"\n"):
            self.close()
            raise UnreadableFile("took too long" if timed_out.is_set() else "the reader stopped")
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise UnreadableFile("odd answer")
        return reply

    def ask(self, op: str, path: Path, which: str = "") -> dict:
        if not self.ready:
            limits = self._line(START_SECONDS).get("ready")
            if not isinstance(limits, list) or len(limits) < 2:
                log.warning("the file reader started without all its limits: %s", str(limits)[:200])
            self.ready = True
        try:
            self.p.stdin.write(json.dumps({"op": op, "path": str(path), "which": which}).encode() + b"\n")
            self.p.stdin.flush()
        except OSError as exc:
            raise UnreadableFile("the reader stopped") from exc
        reply = self._line(SECONDS)
        if "error" in reply:
            kind = str(reply["error"])[:60]
            raise {"UnsafeFile": UnsafeFile, "UnsupportedFile": UnsupportedFile}.get(kind, UnreadableFile)(kind)
        return reply

    @property
    def alive(self) -> bool:
        return self.p.poll() is None

    def close(self) -> None:
        self.p.kill()
        for f in (self.p.stdin, self.p.stdout):
            try:
                f.close()
            except OSError:
                pass
        self.p.wait(10)


class _Spare:
    """Keeps one process ready."""

    def __init__(self):
        self.lock, self.worker = threading.Lock(), None

    def take(self) -> _Worker:
        with self.lock:
            w, self.worker = self.worker, None
        if w is None or not w.alive:
            w = _Worker()
        self.refill()  # now, not when this one is done: the next upload may be right behind
        return w

    def refill(self) -> None:
        with self.lock:
            if self.worker is None or not self.worker.alive:
                self.worker = _Worker()

    def close(self) -> None:
        with self.lock:
            w, self.worker = self.worker, None
        if w is not None:
            w.close()


_spare = _Spare()
atexit.register(_spare.close)


@contextmanager
def batch():
    """Everything read inside uses one process. Batches inside batches share it."""
    if _mode == "inline" or _current.get() is not None:
        yield
        return
    if not _slots.acquire(timeout=SECONDS):
        raise Busy("Relay is busy reading other files, so nothing was changed. Try again in a minute.")
    holder: list = [None]
    token = _current.set(holder)
    try:
        yield
    finally:
        _current.reset(token)
        _slots.release()
        if holder[0] is not None:
            holder[0].close()


def _ask(op: str, path: str | Path, which: str = "") -> dict:
    with batch():
        holder = _current.get()
        if holder[0] is None or not holder[0].alive:
            holder[0] = _spare.take()
        try:
            return holder[0].ask(op, Path(path), which)
        except (KeyError, TypeError, ValueError) as exc:
            raise UnreadableFile("odd answer") from exc


def _checked(make):
    """Turn an answer of the wrong shape into an ordinary "can't read this file"."""
    try:
        return make()
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise UnreadableFile("odd answer") from exc


def _text(v) -> str:
    if not isinstance(v, str):
        raise TypeError("text expected")
    return v


def _cell(loc: str, c: list) -> Cell:
    value, formula, missing, label, header, unit, shown_as = c
    return Cell(locator=loc, value=unpack(value), formula=None if formula is None else _text(formula), cache_missing=bool(missing),
                label=_text(label), header=_text(header), unit=float(unit), shown_as=_text(shown_as))


def extract_workbook(path: str | Path) -> WorkbookCells:
    if _mode == "inline":
        return relay_artifacts.extract_workbook(path)
    r = _ask("workbook", path)
    return _checked(lambda: WorkbookCells({k: _cell(k, c) for k, c in r["cells"].items()}, [_text(w) for w in r["warnings"]]))


def extract_document(path: str | Path) -> list[DocBlock]:
    if _mode == "inline":
        return relay_artifacts.extract_document(path)
    r = _ask("document", path)
    return _checked(lambda: [DocBlock(Path(path).name, _text(loc), _text(text)) for loc, text in r["blocks"]])


def unread_parts(path: str | Path) -> list[str]:
    if _mode == "inline":
        return relay_artifacts.unread_parts(path)
    r = _ask("unread", path)
    return _checked(lambda: [_text(p) for p in r["parts"]])


def _picture(row: list) -> Picture:
    key, locator, places, kind, size, crop = row
    left, top, right, bottom = (float(x) for x in crop)
    return Picture(_text(key), _text(locator), _text(places), _text(kind), int(size), (left, top, right, bottom))


def list_pictures(path: str | Path) -> list[Picture]:
    if _mode == "inline":
        return relay_artifacts.list_pictures(path)
    r = _ask("pictures", path)
    return _checked(lambda: [_picture(p) for p in r["pictures"]])


def picture_bytes(path: str | Path, picture_id: str) -> bytes:
    if _mode == "inline":
        return relay_artifacts.picture_bytes(path, picture_id)
    r = _ask("picture", path, picture_id)
    return _checked(lambda: base64.b64decode(r["data"], validate=True))


def scan_file(path: str | Path) -> list[dict[str, str]]:
    if _mode == "inline":
        from relay_artifacts.safety import scan_file as scan

        return scan(path)
    r = _ask("scan", path)
    return _checked(lambda: [{"where": _text(f["where"]), "text": _text(f["text"])} for f in r["found"]])
