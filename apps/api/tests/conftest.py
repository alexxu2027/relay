import os
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from relay_api import security
from relay_api.config import load_settings
from relay_api.main import create_app
from relay_api.models import Base

# The same password code, with less work per password: hundreds of test sign-ups add up.
REAL_PASSWORD_COST, security._N = security._N, 2**10

API_DIR = Path(__file__).resolve().parents[1]


def _test_url() -> str:
    load_settings()  # loads .env into the environment
    url = os.environ.get("RELAY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("RELAY_TEST_DATABASE_URL not set (run scripts/dev-db-setup.ps1)")
    return url


@pytest.fixture(scope="session")
def engine():
    url = _test_url()
    eng = create_engine(url)
    with eng.begin() as conn:
        conn.execute(text("drop schema public cascade; create schema public;"))
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")  # the migration itself is under test
    yield eng
    eng.dispose()


@pytest.fixture
def app(engine, tmp_path):
    with engine.begin() as conn:
        # Plain deletes: truncate is over 20 times slower on tables this small.
        for t in reversed(Base.metadata.sorted_tables):
            conn.execute(t.delete())
        for seq in conn.execute(text("select sequencename from pg_sequences where schemaname = 'public'")).scalars().all():
            conn.execute(text(f'alter sequence "{seq}" restart'))
    settings = replace(load_settings(), database_url=str(engine.url), storage_dir=tmp_path / "storage", max_upload_bytes=1024 * 1024, rate_limits=False, cleanup_minutes=0,
                       reader=os.environ.get("RELAY_READER", "inline"))  # test_reader.py uses the separate process
    return create_app(settings, engine=engine)


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def server(app):
    """The app running in a real uvicorn server (needed for MCP and the folder helper)."""
    import socket
    import threading
    import time

    import uvicorn

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    deadline = time.time() + 15
    while not srv.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=5)


class User:
    def __init__(self, client, name):
        self.client = client
        self.name = name
        self.email = f"{name.lower()}-{uuid.uuid4().hex[:6]}@example.com"
        r = client.post("/v1/auth/signup", json={"email": self.email, "password": "correct horse battery", "display_name": name})
        assert r.status_code == 201, r.text
        r = client.post("/v1/auth/login", json={"email": self.email, "password": "correct horse battery"})
        assert r.status_code == 200, r.text
        self.token = r.json()["token"]

    @property
    def h(self):
        return {"Authorization": f"Bearer {self.token}"}

    def get(self, url, **kw):
        return self.client.get(url, headers=self.h | kw.pop("headers", {}), **kw)

    def post(self, url, **kw):
        return self.client.post(url, headers=self.h | kw.pop("headers", {}), **kw)

    def new_project(self, name="Pitch"):
        r = self.post("/v1/projects", json={"name": name})
        assert r.status_code == 201, r.text
        return r.json()["project_id"]

    def invite(self, project_id, role="editor"):
        r = self.post(f"/v1/projects/{project_id}/invites", json={"role": role})
        assert r.status_code == 201, r.text
        return r.json()["token"]

    def join(self, invite_token):
        r = self.post(f"/v1/invites/{invite_token}/accept")
        assert r.status_code == 200, r.text
        return r.json()

    def upload(self, project_id, name, data, expected_version, **form):
        return self.post(
            f"/v1/projects/{project_id}/files",
            files={"file": (name, data)},
            data={"expected_version": str(expected_version), **form},
        )

    def access_token(self, project_id, can_write=False):
        r = self.post("/v1/tokens", json={"project_id": project_id, "can_write": can_write, "name": "test"})
        assert r.status_code == 201, r.text
        return r.json()["token"]


@pytest.fixture
def make_user(client):
    return lambda name: User(client, name)


@pytest.fixture
def team(make_user):
    """Alice owns a project; Bob is an editor; Eve is an outsider with her own project."""
    alice, bob, eve = make_user("Alice"), make_user("Bob"), make_user("Eve")
    pid = alice.new_project("Sphere pitch (synthetic)")
    bob.join(alice.invite(pid, "editor"))
    eve_pid = eve.new_project("Eve's project")
    return alice, bob, eve, pid, eve_pid


# ---------------------------------------------------------------- S3 (moto as a real local server)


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
