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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="relay-admin", description="Relay operator commands")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("cleanup", help="delete expired logins, codes, invites and markers")
    c.add_argument("--dry-run", action="store_true", help="count only, delete nothing")
    c.set_defaults(func=cmd_cleanup)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
