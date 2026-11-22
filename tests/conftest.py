import logging
from contextlib import closing, contextmanager

import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from server.database import connect
from server.devices import COOKIE, digest
from server.replies import fixed_reply


@pytest.fixture
def harness(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "index.html").write_text("<title>Test</title>", encoding="utf-8")
    caplog.set_level(logging.INFO, logger="uvicorn.error")

    @contextmanager
    def open_app(generate=fixed_reply, **options):
        database = tmp_path / "test.db"
        app = create_app(database, generate, frontend=frontend, **options)
        with TestClient(app) as client:
            entry = next(record for record in reversed(caplog.records)
                         if record.msg == "Priestess setup code: %s")
            assert client.post("/api/setup", json={"code": entry.args[0], "name": "admin"}).status_code == 201
            yield app, client, database

    return open_app


@pytest.fixture
def session(harness):
    with harness() as instance:
        yield instance


def pair(client, name="peer"):
    code = client.post("/api/pairing-codes").json()["code"]
    with closing(TestClient(client.app)) as peer:
        response = peer.post("/api/devices/pair", json={"code": code, "name": name})
        assert response.status_code == 201
        return response.json()["id"], f"{COOKIE}={peer.cookies.get(COOKIE)}"


def add_other_user(database):
    with connect(database, write=True) as conn:
        user = conn.execute("INSERT INTO users DEFAULT VALUES").lastrowid
        device = conn.execute(
            "INSERT INTO devices(user_id, name, credential_digest, is_admin) VALUES (?, 'other', ?, 1)",
            (user, digest("other-test-token")),
        ).lastrowid
    return device, f"{COOKIE}=other-test-token"


def conversation(client):
    return client.post("/api/conversations/default").json()["conversation_id"]


def message(conversation_id, key="client-id", text="test message"):
    return {"conversation_id": conversation_id, "client_message_id": key, "text": text}
