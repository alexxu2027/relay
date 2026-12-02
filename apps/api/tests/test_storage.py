"""S1: both storage backends pass the same tests. S3 runs against moto as a real local
HTTP server, so the real boto3 code path (signing, HTTP, error codes) is exercised."""

import hashlib
import os
import uuid
from dataclasses import replace

import pytest

from relay_api.storage import LocalStorage, ObjectCorrupt, ObjectMissing, S3Storage, StorageError, make_storage


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture(scope="session")
def s3_endpoint():
    from moto.server import ThreadedMotoServer

    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    srv = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    srv.start()
    host, port = srv.get_host_and_port()
    yield f"http://{host}:{port}"
    srv.stop()


def new_bucket(endpoint: str) -> str:
    import boto3

    name = f"relay-test-{uuid.uuid4().hex[:10]}"
    boto3.client("s3", endpoint_url=endpoint, region_name="us-east-1").create_bucket(Bucket=name)
    return name


@pytest.fixture(params=["local", "s3"])
def store(request, tmp_path):
    if request.param == "local":
        return LocalStorage(tmp_path / "store")
    endpoint = request.getfixturevalue("s3_endpoint")
    return S3Storage(new_bucket(endpoint), endpoint_url=endpoint, region="us-east-1", prefix="relay")


@pytest.mark.parametrize("data", [b"x", bytes(range(256)) * 4, os.urandom(5 * 1024 * 1024)], ids=["1 byte", "binary", "5 MB"])
def test_round_trip(store, data):
    key = sha(data)
    assert store.put(key, data) == key
    assert store.exists(key)
    assert store.get(key) == data


def test_same_content_written_once(store):
    data = b"same bytes"
    store.put(sha(data), data)
    store.put(sha(data), data)
    assert list(store.iter_keys()) == [sha(data)]


@pytest.mark.parametrize("bad", ["../etc/passwd", "ABC", "g" * 64, "A" * 64, "a" * 63, "a" * 65, "", "a" * 62 + "/x"])
def test_bad_keys_refused(store, bad):
    for call in (lambda: store.get(bad), lambda: store.exists(bad), lambda: store.put(bad, b"x")):
        with pytest.raises(ValueError):
            call()


def test_key_must_match_content(store):
    with pytest.raises(ValueError):
        store.put(sha(b"one"), b"two")
    assert not store.exists(sha(b"one"))


def test_missing_object(store):
    with pytest.raises(ObjectMissing):
        store.get(sha(b"never stored"))
    assert not store.exists(sha(b"never stored"))


def test_corruption_detected_on_read(store):
    data = b"original"
    key = sha(data)
    store.put(key, data)
    if isinstance(store, LocalStorage):
        (store.root / key[:2] / key).write_bytes(b"tampered")
    else:
        store.client.put_object(Bucket=store.bucket, Key=store.prefix + key, Body=b"tampered")
    with pytest.raises(ObjectCorrupt):
        store.get(key)


def test_iter_keys_lists_only_objects(store):
    keys = {store.put(sha(d), d) for d in (b"a", b"b", b"c")}
    if isinstance(store, LocalStorage):
        (store.root / "stray.txt").write_text("not an object")
        (store.root / "ab").mkdir(exist_ok=True)
        (store.root / "ab" / "notakey").write_text("x")
    else:
        store.client.put_object(Bucket=store.bucket, Key=store.prefix + "stray.txt", Body=b"x")
    assert set(store.iter_keys()) == keys


def test_check_passes(store):
    store.check()


def test_s3_prefix_separates_apps(s3_endpoint):
    bucket = new_bucket(s3_endpoint)
    a = S3Storage(bucket, s3_endpoint, "us-east-1", prefix="app-a")
    b = S3Storage(bucket, s3_endpoint, "us-east-1", prefix="app-b")
    a.put(sha(b"only a"), b"only a")
    assert a.exists(sha(b"only a"))
    assert not b.exists(sha(b"only a"))
    assert list(b.iter_keys()) == []


@pytest.mark.parametrize("prefix", ["../x", "a/../b", "has space", "x" * 201])
def test_s3_bad_prefix_refused(prefix):
    with pytest.raises(ValueError):
        S3Storage("bucket", "http://127.0.0.1:1", "us-east-1", prefix=prefix)


def test_s3_missing_bucket_fails_check(s3_endpoint):
    s = S3Storage(f"missing-{uuid.uuid4().hex[:8]}", s3_endpoint, "us-east-1")
    with pytest.raises(StorageError):
        s.check()


def test_s3_unreachable_endpoint_is_storage_error():
    from botocore.config import Config
    import boto3

    client = boto3.client("s3", endpoint_url="http://127.0.0.1:9", region_name="us-east-1",
                          config=Config(retries={"max_attempts": 1}, connect_timeout=1, read_timeout=1))
    s = S3Storage("bucket", client=client)
    with pytest.raises(StorageError):
        s.check()
    with pytest.raises(StorageError):
        s.get(sha(b"x"))
    with pytest.raises(StorageError):
        s.put(sha(b"x"), b"x")


def test_make_storage_rejects_unknown(tmp_path):
    from relay_api.config import load_settings

    with pytest.raises(ValueError):
        make_storage(replace(load_settings(), storage_backend="ftp", storage_dir=tmp_path))
    with pytest.raises(ValueError):
        make_storage(replace(load_settings(), storage_backend="s3", s3_bucket=""))


# ------------------------------------------------------------ whole app on S3


@pytest.fixture
def s3_client(app, s3_endpoint):
    from fastapi.testclient import TestClient

    app.state.storage = S3Storage(new_bucket(s3_endpoint), s3_endpoint, "us-east-1", prefix="relay")
    from relay_api.analysis import run_after_upload

    app.state.after_upload = run_after_upload(app.state.storage)
    return TestClient(app)


def test_app_upload_download_on_s3(s3_client):
    from conftest import User

    alice = User(s3_client, "Alice")
    pid = alice.new_project()
    r = alice.upload(pid, "Notes – draft.txt", b"hello from s3", 0)
    assert r.status_code == 201, r.text
    aid = r.json()["artifact_id"]
    r = alice.get(f"/v1/projects/{pid}/files/{aid}/content")
    assert r.status_code == 200 and r.content == b"hello from s3"
    assert s3_client.get("/ready").json() == {"status": "ready", "storage": "s3"}


def test_app_reports_missing_and_damaged_objects(s3_client, app):
    from conftest import User

    alice = User(s3_client, "Alice")
    pid = alice.new_project()
    aid = alice.upload(pid, "a.txt", b"will vanish", 0).json()["artifact_id"]
    st = app.state.storage
    st.client.delete_object(Bucket=st.bucket, Key=st.prefix + sha(b"will vanish"))
    r = alice.get(f"/v1/projects/{pid}/files/{aid}/content")
    assert r.status_code == 500 and r.json()["code"] == "file_unavailable"
    assert "will vanish" not in r.text

    aid2 = alice.upload(pid, "b.txt", b"will rot", 0).json()["artifact_id"]
    st.client.put_object(Bucket=st.bucket, Key=st.prefix + sha(b"will rot"), Body=b"rotten")
    r = alice.get(f"/v1/projects/{pid}/files/{aid2}/content")
    assert r.status_code == 503 and r.json()["code"] == "storage_unavailable"


def test_ready_fails_when_bucket_gone(s3_client, app, s3_endpoint):
    app.state.storage = S3Storage(f"gone-{uuid.uuid4().hex[:8]}", s3_endpoint, "us-east-1")
    from fastapi.testclient import TestClient

    r = TestClient(app, raise_server_exceptions=False).get("/ready")
    assert r.status_code == 503
