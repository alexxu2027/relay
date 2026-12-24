"""Reads files in a process of its own, with as little power as possible (ADR 0030).

Started by relay_api.reader as `python -I -m relay_artifacts.worker`. It gets one JSON line per
file on stdin and answers with one JSON line. Before it reads anything it gives up what it can:

- Python code in it can't open files other than the one it was asked for, write anywhere, use the
  network, or start programs (an audit hook, which can't be removed again).
- Windows: it runs at low integrity, so it can't change the person's files or other programs, and
  in a job with a memory limit and room for no other process. Linux: memory and file size limits.

What this doesn't stop: a bug in the C code of the XML parser could get around the Python part
and still read files the account can read. That would take a container or a separate account.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from datetime import date, datetime, time, timedelta

MEMORY = 2 * 1024**3


def pack(v):
    """A cell's value as JSON. Dates become {"d": kind, "v": text}."""
    if v is None or isinstance(v, (str, bool, int, float)):
        return v
    for kind, cls in (("datetime", datetime), ("date", date), ("time", time)):
        if isinstance(v, cls):
            return {"d": kind, "v": v.isoformat()}
    if isinstance(v, timedelta):
        return {"d": "timedelta", "v": v.total_seconds()}
    return str(v)


def unpack(v):
    if not isinstance(v, dict):
        return v
    kind, value = v["d"], v["v"]
    if kind == "timedelta":
        return timedelta(seconds=float(value))
    return {"datetime": datetime, "date": date, "time": time}[kind].fromisoformat(value)


CELL = ("value", "formula", "cache_missing", "label", "header", "unit", "shown_as")


def answer(op: str, path: str, which: str = "") -> dict:
    from .extract import extract_document, extract_workbook, unread_parts
    from .pictures import list_pictures, picture_bytes
    from .safety import scan_file

    if op == "workbook":
        wb = extract_workbook(path)
        return {"cells": {k: [pack(getattr(c, f)) for f in CELL] for k, c in wb.cells.items()}, "warnings": wb.warnings}
    if op == "document":
        return {"blocks": [[b.locator, b.text] for b in extract_document(path)]}
    if op == "unread":
        return {"parts": unread_parts(path)}
    if op == "scan":
        return {"found": scan_file(path)}
    if op == "pictures":
        return {"pictures": [[p.id, p.locator, p.places, p.kind, p.size, list(p.crop)] for p in list_pictures(path)]}
    if op == "picture":
        return {"data": base64.b64encode(picture_bytes(path, which)).decode()}
    raise ValueError("unknown request")


# ---------------------------------------------------------------- giving up power


def _windows_limits() -> list[str]:
    import ctypes
    from ctypes import wintypes as w

    k, a = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("advapi32", use_last_error=True)
    done = []

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", w.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k.CreateJobObjectW.restype = k.GetCurrentProcess.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    me, job, info = k.GetCurrentProcess(), k.CreateJobObjectW(None, None), Extended()
    info.Basic.LimitFlags = 0x8 | 0x100 | 0x400  # one process, memory per process, no crash dialog
    info.Basic.ActiveProcessLimit, info.ProcessMemoryLimit = 1, MEMORY
    # The job handle is left open on purpose: the limits last as long as this process.
    if job and k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)) and k.AssignProcessToJobObject(job, me):
        done.append("job")

    class Label(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", w.DWORD)]

    a.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    a.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]
    a.SetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    token, sid = w.HANDLE(), ctypes.c_void_p()
    if a.OpenProcessToken(me, 0x0080 | 0x0008, ctypes.byref(token)) and a.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid)):
        label = Label(sid, 0x20)
        if a.SetTokenInformation(token, 25, ctypes.byref(label), ctypes.sizeof(label)):
            done.append("low integrity")
    return done


def _unix_limits() -> list[str]:
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return ["memory", "no writing"]


_BLOCKED = ("socket.", "subprocess.", "shutil.", "winreg.", "ctypes.", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.startfile",
            "os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.link", "os.symlink", "os.truncate", "os.chmod", "os.chown", "os.putenv", "os.kill",
            "_winapi.", "tempfile.", "webbrowser.", "urllib.", "ftplib.", "smtplib.", "http.", "pty.", "signal.pthread_kill")


def _lock(allowed: set[str]) -> None:
    """From here on, only Python's own files and the ones in `allowed` can be opened, to read."""
    norm = lambda p: os.path.normcase(os.path.abspath(os.fsdecode(p)))  # noqa: E731
    roots = tuple({norm(p) + os.sep for p in (sys.prefix, sys.base_prefix, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))})
    writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def hook(event: str, args: tuple) -> None:
        if event == "open":
            path, mode, flags = args
            if isinstance(path, int):
                return
            if (mode and set(mode) & set("wax+")) or (isinstance(flags, int) and flags & writing):
                raise PermissionError("the file reader may not write files")
            here = norm(path)
            if here not in allowed and not here.startswith(roots):
                raise PermissionError("the file reader may only open the file it was given")
        elif event in ("os.listdir", "os.scandir"):
            if not (norm(args[0] or ".") + os.sep).startswith(roots):
                raise PermissionError("the file reader may not look in folders")
        elif event.startswith(_BLOCKED):
            raise PermissionError(f"the file reader may not do this: {event}")

    sys.addaudithook(hook)


def main() -> None:
    # Answers go out on a private copy of stdout, so a stray print can't get mixed in.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    requests = os.fdopen(0, "r", encoding="utf-8", closefd=False)
    # Load everything first; afterwards there is less to allow.
    import docx  # noqa: F401
    import openpyxl  # noqa: F401
    import pptx  # noqa: F401
    from pptx.enum import shapes  # noqa: F401

    from . import extract, pictures, safety  # noqa: F401

    try:
        limits = _windows_limits() if sys.platform == "win32" else _unix_limits()
    except Exception as exc:
        limits = [f"failed: {type(exc).__name__}"]
    allowed: set[str] = set()
    _lock(allowed)

    def say(reply: dict) -> None:
        out.write(json.dumps(reply) + "\n")
        out.flush()

    say({"ready": limits})
    for line in requests:
        ask = json.loads(line)
        path = ask["path"]
        allowed.clear()
        allowed.add(os.path.normcase(os.path.abspath(path)))
        try:
            reply = answer(ask["op"], path, str(ask.get("which", "")))
        except BaseException as exc:  # also MemoryError and RecursionError
            reply = {"error": type(exc).__name__}
        say(reply)


if __name__ == "__main__":
    main()
