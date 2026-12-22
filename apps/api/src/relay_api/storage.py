"""Original file storage, addressed by SHA-256. Stored files are never modified.

Two backends share one interface: LocalStorage (a folder) and S3Storage (any S3-compatible
store, such as Cloudflare R2 or AWS S3). Both refuse a key that doesn't match the content
and re-check the hash on every read, so a bug or a damaged disk can't serve the wrong bytes.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

KEY_RE = re.compile(r"^[0-9a-f]{64}$")


class StorageError(Exception):
    """Storage failed or returned bad data. Never shown to users verbatim."""


class ObjectMissing(StorageError):
    pass


class ObjectCorrupt(StorageError):
    pass


def check_key(key: str) -> str:
    if not isinstance(key, str) or not KEY_RE.match(key):
        raise ValueError("invalid storage key")
    return key


def _verify(key: str, data: bytes) -> bytes:
    if hashlib.sha256(data).hexdigest() != key:
        raise ObjectCorrupt(f"stored object {key[:12]}… does not match its hash")
    return data


class Storage(Protocol):
    name: str

    def put(self, sha256: str, data: bytes) -> str: ...
    def get(self, key: str) -> bytes: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def iter_keys(self) -> Iterator[str]: ...
    def check(self) -> None: ...


class LocalStorage:
    name = "local"

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        check_key(key)
        return self.root / key[:2] / key

    def put(self, sha256: str, data: bytes) -> str:
        path = self._path(sha256)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ValueError("storage key does not match content")
        if path.exists():
            return sha256
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return sha256

    def get(self, key: str) -> bytes:
        path = self._path(key)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise ObjectMissing(f"stored object {key[:12]}… is missing") from None
        return _verify(key, data)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def iter_keys(self) -> Iterator[str]:
        for sub in sorted(self.root.iterdir()) if self.root.exists() else []:
            if sub.is_dir() and len(sub.name) == 2:
                for f in sorted(sub.iterdir()):
                    if KEY_RE.match(f.name) and f.name[:2] == sub.name:
                        yield f.name

    def check(self) -> None:
        if not self.root.is_dir() or not os.access(self.root, os.W_OK):
            raise StorageError("local storage folder is missing or not writable")


class S3Storage:
    """S3-compatible storage. Credentials come from the standard AWS environment variables
    (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY) or the usual boto3 sources."""

    name = "s3"

    def __init__(self, bucket: str, endpoint_url: str | None = None, region: str | None = None, prefix: str = "", client=None):
        if not bucket:
            raise ValueError("RELAY_S3_BUCKET is required for S3 storage")
        prefix = (prefix or "").strip("/")
        if prefix and (".." in prefix.split("/") or not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", prefix)):
            raise ValueError("RELAY_S3_PREFIX may only contain letters, digits, '.', '_', '-' and '/'")
        self.bucket = bucket
        self.prefix = prefix + "/" if prefix else ""
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url or None,
                region_name=region or None,
                config=Config(retries={"max_attempts": 3, "mode": "standard"}, connect_timeout=5, read_timeout=30),
            )
        self.client = client

    def _key(self, key: str) -> str:
        return self.prefix + check_key(key)

    def _missing(self, exc) -> bool:
        code = str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))
        return code in ("404", "NoSuchKey", "NotFound")

    def put(self, sha256: str, data: bytes) -> str:
        k = self._key(sha256)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ValueError("storage key does not match content")
        if self.exists(sha256):
            return sha256
        try:
            self.client.put_object(Bucket=self.bucket, Key=k, Body=data, ContentType="application/octet-stream")
        except Exception as exc:
            raise StorageError(f"could not store object: {type(exc).__name__}") from exc
        return sha256

    def get(self, key: str) -> bytes:
        k = self._key(key)
        try:
            data = self.client.get_object(Bucket=self.bucket, Key=k)["Body"].read()
        except Exception as exc:
            if self._missing(exc):
                raise ObjectMissing(f"stored object {key[:12]}… is missing") from None
            raise StorageError(f"could not read object: {type(exc).__name__}") from exc
        return _verify(key, data)

    def exists(self, key: str) -> bool:
        k = self._key(key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=k)
            return True
        except Exception as exc:
            if self._missing(exc):
                return False
            raise StorageError(f"could not check object: {type(exc).__name__}") from exc

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=self._key(key))
        except Exception as exc:
            raise StorageError(f"could not delete object: {type(exc).__name__}") from exc

    def iter_keys(self) -> Iterator[str]:
        paginator = self.client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self.prefix):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(self.prefix):]
                if KEY_RE.match(name):
                    yield name

    def check(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except Exception as exc:
            raise StorageError(f"S3 bucket is not reachable: {type(exc).__name__}") from exc


def make_storage(settings) -> Storage:
    kind = getattr(settings, "storage_backend", "local")
    if kind == "local":
        return LocalStorage(settings.storage_dir)
    if kind == "s3":
        return S3Storage(settings.s3_bucket, settings.s3_endpoint or None, settings.s3_region or None, settings.s3_prefix)
    raise ValueError(f"unknown RELAY_STORAGE value: {kind!r} (use local or s3)")
