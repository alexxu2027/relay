"""Operator commands: `uv run relay-admin <command>`. Run on the server, with the same
environment as the app. Nothing here is reachable over HTTP."""

from __future__ import annotations

import argparse
import json
import sys

from .config import load_settings
from .db import make_engine, make_sessionmaker, transaction


def _factory():
    settings = load_settings()
    return settings, make_sessionmaker(make_engine(settings.database_url))


def cmd_cleanup(args) -> int:
    from .maintenance import cleanup

    _, factory = _factory()
    with transaction(factory) as db:
        counts = cleanup(db, dry_run=args.dry_run)
        if args.dry_run:
            db.rollback()
    print(json.dumps({"dry_run": args.dry_run, "deleted": counts}, indent=2))
    return 0


def _engine_and_storage():
    from .storage import make_storage

    settings = load_settings()
    return make_engine(settings.database_url), make_storage(settings)


def cmd_backup(args) -> int:
    from .backup import backup

    engine, storage = _engine_and_storage()
    m = backup(engine, storage, args.out)
    rows = sum(t["rows"] for t in m["tables"].values())
    print(f"Backup written to {args.out}: {rows} rows, {len(m['files'])} files, schema {m['schema_revision']}.")
    return 0


def cmd_verify(args) -> int:
    from .backup import BackupError, verify

    try:
        m = verify(args.src, load_settings().database_url)
    except BackupError as exc:
        print(f"Backup is NOT usable: {exc}")
        return 1
    print(f"Backup is complete and undamaged: {sum(t['rows'] for t in m['tables'].values())} rows, {len(m['files'])} files.")
    return 0


def cmd_restore(args) -> int:
    from .backup import BackupError, restore

    engine, storage = _engine_and_storage()
    try:
        m = restore(engine, storage, args.src, wipe=args.i_know_this_wipes)
    except BackupError as exc:
        print(f"Restore refused, nothing was changed in the database: {exc}")
        return 1
    print(f"Restored {sum(t['rows'] for t in m['tables'].values())} rows and {len(m['files'])} files.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="relay-admin", description="Relay operator commands")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("cleanup", help="delete expired logins, codes, invites and markers")
    c.add_argument("--dry-run", action="store_true", help="count only, delete nothing")
    c.set_defaults(func=cmd_cleanup)
    b = sub.add_parser("backup", help="write a full backup (database rows and stored files) to a new folder")
    b.add_argument("--out", required=True)
    b.set_defaults(func=cmd_backup)
    v = sub.add_parser("verify-backup", help="check a backup folder without restoring it")
    v.add_argument("--from", dest="src", required=True)
    v.set_defaults(func=cmd_verify)
    r = sub.add_parser("restore", help="restore a backup into an empty database and the configured storage")
    r.add_argument("--from", dest="src", required=True)
    r.add_argument("--i-know-this-wipes", action="store_true", help="delete every row in the target database first")
    r.set_defaults(func=cmd_restore)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
