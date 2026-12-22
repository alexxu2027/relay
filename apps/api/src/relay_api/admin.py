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


def cmd_backup_daily(args) -> int:
    """For a scheduled job: a dated backup, checked straight away, then old ones removed. Only a
    good new backup lets an old one go. Everything is also written to backup.log in the folder."""
    import re
    import shutil
    from datetime import datetime
    from pathlib import Path

    from .backup import backup, verify

    root = Path(args.dir)
    root.mkdir(parents=True, exist_ok=True)

    def say(text: str) -> None:
        print(text)
        with open(root / "backup.log", "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}\n")

    out = root / f"relay-{datetime.now():%Y%m%d-%H%M%S}"
    try:
        engine, storage = _engine_and_storage()
        backup(engine, storage, str(out))
        m = verify(str(out), load_settings().database_url)
    except Exception as exc:
        say(f"FAILED {out.name}: {type(exc).__name__}. Old backups were kept.")
        return 1
    say(f"OK {out.name}: {sum(t['rows'] for t in m['tables'].values())} rows, {len(m['files'])} files, checked.")
    mine = sorted(d for d in root.iterdir() if re.fullmatch(r"relay-\d{8}-\d{6}", d.name) and (d / "manifest.json").is_file())
    for old in mine[: -args.keep]:
        shutil.rmtree(old)
        say(f"Removed {old.name}: only the newest {args.keep} are kept.")
    return 0


def cmd_accounts(args) -> int:
    from sqlalchemy import func, select

    from .models import User

    _, factory = _factory()
    with transaction(factory) as db:
        n = db.scalar(select(func.count()).select_from(User))
    print(f"{n} accounts.")
    return 0 if n else 1


def _find_user(db, email: str):
    from sqlalchemy import select

    from .models import User

    return db.scalar(select(User).where(User.email == email.strip().lower()))


def cmd_reset_link(args) -> int:
    """For when Relay sends no email. Give the link only to the person it belongs to."""
    from .accounts import new_link

    settings, factory = _factory()
    with transaction(factory) as db:
        user = _find_user(db, args.email)
        if user is None:
            print("There's no account with that email.")
            return 1
        raw = new_link(db, user, "reset")
    print(f"{(args.address or settings.base_url).rstrip('/')}/reset?t={raw}\nIt works once, for one hour. Anyone who has it can set a new password for this account.")
    return 0


def cmd_two_step_off(args) -> int:
    """For someone who lost both their phone and their recovery codes."""
    from .accounts import clear_two_step

    _, factory = _factory()
    with transaction(factory) as db:
        user = _find_user(db, args.email)
        if user is None:
            print("There's no account with that email.")
            return 1
        clear_two_step(user)
    print("Two-step sign-in is off for this account. The password still works; they can set it up again on their account page.")
    return 0


def _keep(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("keep at least 1")
    return n


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="relay-admin", description="Relay operator commands")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("cleanup", help="delete expired logins, codes, invites and markers")
    c.add_argument("--dry-run", action="store_true", help="count only, delete nothing")
    c.set_defaults(func=cmd_cleanup)
    b = sub.add_parser("backup", help="write a full backup (database rows and stored files) to a new folder")
    b.add_argument("--out", required=True)
    b.set_defaults(func=cmd_backup)
    d = sub.add_parser("backup-daily", help="make and check a dated backup in a folder, and keep only the newest ones")
    d.add_argument("--dir", required=True)
    d.add_argument("--keep", type=_keep, default=14)
    d.set_defaults(func=cmd_backup_daily)
    a = sub.add_parser("accounts", help="count accounts; exit code 1 if there are none")
    a.set_defaults(func=cmd_accounts)
    q = sub.add_parser("reset-link", help="print a one-time link that lets someone choose a new password")
    q.add_argument("--email", required=True)
    q.add_argument("--address", help="Relay's public address, if it isn't in the settings")
    q.set_defaults(func=cmd_reset_link)
    o = sub.add_parser("two-step-off", help="turn two-step sign-in off for someone who lost their phone and recovery codes")
    o.add_argument("--email", required=True)
    o.set_defaults(func=cmd_two_step_off)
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
