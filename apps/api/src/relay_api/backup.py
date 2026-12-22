"""Backups that are proven to restore (S4).

A backup is one folder:
    db/<table>.jsonl   one JSON object per row, tables in foreign-key order
    files/<sha256>     every stored file a version points to
    manifest.json      written last: schema version, row counts, a hash of every file

Rows are read in one REPEATABLE READ transaction, so the snapshot is consistent. Uploads
store the file before the version row commits, so every version in the snapshot has its
file. A folder without manifest.json is an unfinished backup and is never restored.

Why not pg_dump: the client must match the server version (that breaks on mixed machines
and CI), and files live outside the database anyway. This format covers both. At larger
scale, add the host's own Postgres backups and bucket versioning.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import BigInteger, DateTime, Integer, Table, func, insert, select, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.engine import Engine

from .models import Base
from .services import CONTENT_LOCK
from .storage import KEY_RE, Storage

FORMAT = "relay-backup/1"
API_DIR = Path(__file__).resolve().parents[2]


class BackupError(Exception):
    """The backup is incomplete, damaged or doesn't fit this database. Nothing was written."""


# ---------------------------------------------------------------- encoding


def _encode(v: Any) -> Any:
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else str(v)
    if isinstance(v, (bytes, memoryview)):
        return {"$b64": base64.b64encode(bytes(v)).decode()}
    return v


def _decoder(table: Table):
    kinds = {}
    for c in table.columns:
        if isinstance(c.type, UUID):
            kinds[c.name] = "uuid"
        elif isinstance(c.type, DateTime):
            kinds[c.name] = "dt"

    def decode(row: dict) -> dict:
        out = {}
        for k, v in row.items():
            if k not in table.c:
                raise BackupError(f"{table.name}: unknown column {k!r}; the backup doesn't match this schema")
            if v is not None and kinds.get(k) == "uuid":
                v = uuid.UUID(v)
            elif v is not None and kinds.get(k) == "dt":
                v = datetime.fromisoformat(v)
            elif isinstance(v, dict) and set(v) == {"$b64"} and not isinstance(table.c[k].type, JSONB):
                v = base64.b64decode(v["$b64"])
            out[k] = v
        return out

    return decode


def _sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tables() -> list[Table]:
    return list(Base.metadata.sorted_tables)


def _alembic_cfg(url: str):
    from alembic.config import Config

    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.attributes["url"] = url
    return cfg


def _known_revisions(url: str) -> set[str]:
    from alembic.script import ScriptDirectory

    return {r.revision for r in ScriptDirectory.from_config(_alembic_cfg(url)).walk_revisions()}


# ---------------------------------------------------------------- backup


def backup(engine: Engine, storage: Storage, out: Path) -> dict:
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise BackupError(f"{out} is not empty; pick a new folder")
    (out / "db").mkdir(parents=True, exist_ok=True)
    (out / "files").mkdir(exist_ok=True)

    manifest: dict[str, Any] = {"format": FORMAT, "tables": {}, "files": {}}
    keys: set[str] = set()
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        # Keeps the cleanup from erasing a stored file between reading the rows and copying it.
        with conn.begin(), engine.connect() as hold, hold.begin():
            hold.execute(text("select pg_advisory_xact_lock_shared(:k)"), {"k": CONTENT_LOCK})
            manifest["schema_revision"] = conn.execute(text("select version_num from alembic_version")).scalar_one()
            manifest["taken_at"] = conn.execute(text("select now()")).scalar_one().isoformat()
            for t in _tables():
                path = out / "db" / f"{t.name}.jsonl"
                n = 0
                order = list(t.primary_key.columns) or list(t.columns)
                with path.open("w", encoding="utf-8", newline="\n") as f:
                    for row in conn.execute(select(t).order_by(*order)).mappings():
                        f.write(json.dumps({k: _encode(v) for k, v in row.items()}, ensure_ascii=False, sort_keys=True) + "\n")
                        n += 1
                        if t.name == "artifact_versions":
                            keys.add(row["storage_key"])
                manifest["tables"][t.name] = {"rows": n, "sha256": _sha_file(path)}

            for key in sorted(keys):
                data = storage.get(key)  # re-checks the hash; a damaged source file fails the backup
                (out / "files" / key).write_bytes(data)
                manifest["files"][key] = len(data)

    tmp = out / "manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, out / "manifest.json")
    return manifest


# ---------------------------------------------------------------- verify


def verify(src: Path, url: str | None = None) -> dict:
    """Checks everything without writing anything. Returns the manifest."""
    src = Path(src)
    mpath = src / "manifest.json"
    if not mpath.is_file():
        raise BackupError("manifest.json is missing: this backup did not finish")
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
    except ValueError:
        raise BackupError("manifest.json is not valid JSON") from None
    if manifest.get("format") != FORMAT:
        raise BackupError(f"unknown backup format {manifest.get('format')!r}")
    if url is not None and manifest.get("schema_revision") not in _known_revisions(url):
        raise BackupError(
            f"backup schema {manifest.get('schema_revision')!r} is unknown to this version of Relay (is the backup newer than the code?)"
        )
    expected = {t.name for t in _tables()}
    if set(manifest["tables"]) != expected:
        missing, extra = expected - set(manifest["tables"]), set(manifest["tables"]) - expected
        raise BackupError(f"backup tables don't match this schema (missing {sorted(missing)}, extra {sorted(extra)})")
    for name, info in manifest["tables"].items():
        p = src / "db" / f"{name}.jsonl"
        if not p.is_file():
            raise BackupError(f"db/{name}.jsonl is missing")
        if _sha_file(p) != info["sha256"]:
            raise BackupError(f"db/{name}.jsonl has been changed or damaged")
    needed = set()
    with (src / "db" / "artifact_versions.jsonl").open(encoding="utf-8") as f:
        for line in f:
            needed.add(json.loads(line)["storage_key"])
    if needed - set(manifest["files"]):
        raise BackupError(f"{len(needed - set(manifest['files']))} stored file(s) are not listed in the manifest")
    for key in manifest["files"]:
        if not KEY_RE.match(key):
            raise BackupError(f"bad file name in manifest: {key!r}")
        p = src / "files" / key
        if not p.is_file():
            raise BackupError(f"files/{key[:12]}… is missing")
        if _sha_file(p) != key:
            raise BackupError(f"files/{key[:12]}… has been changed or damaged")
    return manifest


# ---------------------------------------------------------------- restore


def _row_count(conn) -> int:
    return sum(conn.execute(select(func.count()).select_from(t)).scalar_one() for t in _tables())


def _has_schema(conn) -> bool:
    return conn.execute(text("select to_regclass('public.alembic_version')")).scalar() is not None


def restore(engine: Engine, storage: Storage, src: Path, wipe: bool = False) -> dict:
    """Restore into an empty database (or with wipe=True, a database whose rows are deleted
    first). Every check runs before anything is written."""
    src = Path(src)
    url = engine.url.render_as_string(hide_password=False)
    manifest = verify(src, url)

    with engine.connect() as conn:
        if _has_schema(conn):
            current = conn.execute(text("select version_num from alembic_version")).scalar()
            if _row_count(conn) and not wipe:
                raise BackupError("the target database is not empty; restore refuses to overwrite it")
            if current != manifest["schema_revision"]:
                raise BackupError(
                    f"target schema is at {current!r} but the backup is {manifest['schema_revision']!r}; restore into an empty database"
                )
            fresh = False
        else:
            fresh = True

    if fresh:
        from alembic import command

        command.upgrade(_alembic_cfg(url), manifest["schema_revision"])

    for key in manifest["files"]:
        storage.put(key, (src / "files" / key).read_bytes())

    with engine.begin() as conn:
        if wipe:
            names = ", ".join(t.name for t in _tables())
            conn.execute(text(f"truncate {names} restart identity cascade"))
        for t in _tables():
            decode = _decoder(t)
            batch: list[dict] = []
            with (src / "db" / f"{t.name}.jsonl").open(encoding="utf-8") as f:
                for line in f:
                    batch.append(decode(json.loads(line)))
                    if len(batch) >= 500:
                        conn.execute(insert(t), batch)
                        batch = []
            if batch:
                conn.execute(insert(t), batch)
        # Carry the auto-numbered ids on from the highest restored value.
        for t in _tables():
            pk = list(t.primary_key.columns)
            if len(pk) == 1 and isinstance(pk[0].type, (Integer, BigInteger)) and pk[0].autoincrement in (True, "auto"):
                seq = conn.execute(text("select pg_get_serial_sequence(:t, :c)"), {"t": t.name, "c": pk[0].name}).scalar()
                if seq:
                    conn.execute(
                        text(f"select setval(:s, coalesce((select max({pk[0].name}) from {t.name}), 0) + 1, false)"),
                        {"s": seq},
                    )
        for t in _tables():
            n = conn.execute(select(func.count()).select_from(t)).scalar_one()
            if n != manifest["tables"][t.name]["rows"]:
                raise BackupError(f"{t.name}: restored {n} rows, expected {manifest['tables'][t.name]['rows']}")
    return manifest
