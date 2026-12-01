"""relay-sync: keep a folder in step with a Relay project.

  relay-sync init FOLDER --server URL --project ID [--token TOKEN | env RELAY_TOKEN]
  relay-sync sync FOLDER            one pass
  relay-sync watch FOLDER [--every 10]
  relay-sync edit FOLDER NAME       tell collaborators you're editing NAME
  relay-sync done FOLDER NAME       release it
  relay-sync status FOLDER

The token is a Relay access token with write access, created on the project page.
If --token is given to init it is saved in FOLDER/.relay/config.json (readable by anyone
who can read that folder). Prefer the RELAY_TOKEN environment variable on shared machines.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

from .engine import STATE_DIR, Syncer


def _config_path(folder: Path) -> Path:
    return folder / STATE_DIR / "config.json"


def _load(folder: Path) -> tuple[Syncer, str]:
    cfg_path = _config_path(folder)
    if not cfg_path.exists():
        raise SystemExit(f"{folder} is not set up. Run: relay-sync init {folder} --server ... --project ...")
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    token = os.environ.get("RELAY_TOKEN") or cfg.get("token")
    if not token:
        raise SystemExit("No token: set RELAY_TOKEN or run init with --token.")
    s = Syncer(folder, cfg["server"], token, cfg["project_id"])
    me = s.http.get("/v1/me")
    if me.status_code != 200:
        raise SystemExit(f"Relay rejected the token ({me.status_code}). Create a new one on the project page.")
    return s, me.json()["display_name"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="relay-sync", description="Keep a folder in step with a Relay project.")
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("folder", type=Path)
    i.add_argument("--server", required=True)
    i.add_argument("--project", required=True)
    i.add_argument("--token")
    for name in ("sync", "status"):
        sub.add_parser(name).add_argument("folder", type=Path)
    w = sub.add_parser("watch")
    w.add_argument("folder", type=Path)
    w.add_argument("--every", type=float, default=10.0)
    for name in ("edit", "done"):
        e = sub.add_parser(name)
        e.add_argument("folder", type=Path)
        e.add_argument("name")
    a = p.parse_args(argv)

    if a.cmd == "init":
        a.folder.mkdir(parents=True, exist_ok=True)
        cfg = {"server": a.server.rstrip("/"), "project_id": a.project}
        if a.token:
            cfg["token"] = a.token
        _config_path(a.folder).parent.mkdir(parents=True, exist_ok=True)
        _config_path(a.folder).write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        s, me = _load(a.folder)
        print(f"Set up {a.folder} for project {a.project} as {me}. Run: relay-sync watch {a.folder}")
        return 0

    s, me = _load(a.folder)
    try:
        if a.cmd == "sync":
            for line in s.sync_once(me).lines() or ["up to date"]:
                print(line)
        elif a.cmd == "watch":
            print(f"Watching {a.folder} every {a.every:g}s as {me}. Ctrl+C to stop.")
            while True:
                try:
                    for line in s.sync_once(me).lines():
                        print(time.strftime("%H:%M:%S"), line, flush=True)
                except (httpx.HTTPError, RuntimeError) as exc:
                    print(time.strftime("%H:%M:%S"), f"error: {exc} (will retry)", flush=True)
                time.sleep(a.every)
        elif a.cmd in ("edit", "done"):
            r = s.set_editing(a.name, release=a.cmd == "done")
            print(f"{a.name}: {'you are editing it' if r['editing_by'] else 'released'}")
        elif a.cmd == "status":
            st = s.load_state()
            remote = s.remote_files()
            for name, f in sorted(remote.items()):
                base = st["files"].get(name)
                mark = "in sync" if base and base["version"] == f["version"] else "behind"
                ed = f" (editing: {f['editing']['by']})" if f.get("editing") else ""
                print(f"{name}: v{f['version']} by {f['uploaded_by']} - {mark}{ed}")
            for name, c in st["conflicts"].items():
                print(f"CONFLICT {name}: resolve, then delete '{c['copy']}'")
    except KeyboardInterrupt:
        return 130
    except RuntimeError as exc:
        print(f"relay-sync: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
