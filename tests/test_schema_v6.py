import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from server import database
from server.devices import digest

from conftest import conversation, message


@pytest.fixture
def previous_database(tmp_path):
    path = tmp_path / "v5.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        for migration in database.MIGRATIONS[:5]:
            for statement in migration:
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 5")
        conn.execute("INSERT INTO users DEFAULT VALUES")
        conn.execute("INSERT INTO devices(user_id,name,credential_digest) VALUES(1,'old','digest')")
        conn.execute("INSERT INTO conversations(user_id) VALUES(1)")
        conn.execute(
            "INSERT INTO messages(conversation_id,device_id,sequence,client_message_id,body) "
            "VALUES(1,1,1,'old','old message')"
        )
        conn.execute(
            "INSERT INTO events(user_id,conversation_id,kind,payload) VALUES(1,1,'message.created','{}')"
        )
        conn.execute("INSERT INTO device_actions(device_id,kind,expires_at) VALUES(1,'show',unixepoch())")
        conn.execute("INSERT INTO pairing_codes(digest,user_id,expires_at) VALUES('old-code',1,unixepoch())")
    return path


def test_v6_migration_keeps_v5_records(previous_database):
    assert database.migrate(previous_database) == database.migrate(previous_database) == len(database.MIGRATIONS)
    with database.connect(previous_database) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
        assert tuple(conn.execute("SELECT body,source,external_message_id FROM messages").fetchone()) == (
            "old message", "web", None,
        )
        assert conn.execute("SELECT timezone FROM users").fetchone()[0] == "Asia/Shanghai"
        assert tuple(conn.execute("SELECT kind,scope FROM pairing_codes").fetchone()) == ("device", None)
        for table in ("devices", "conversations", "events", "device_actions"):
            assert conn.execute(f"SELECT id FROM {table}").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v6_rolls_back_when_a_migration_statement_fails(previous_database, monkeypatch):
    migrations = database.MIGRATIONS
    monkeypatch.setattr(database, "MIGRATIONS", migrations[:5] + (
        (migrations[5][0], "ALTER TABLE missing_table ADD COLUMN invalid TEXT"),
    ))
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        database.migrate(previous_database)
    with database.connect(previous_database) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        assert "source" not in [row["name"] for row in conn.execute("PRAGMA table_info(messages)")]
        assert conn.execute("SELECT body FROM messages").fetchone()[0] == "old message"
    monkeypatch.setattr(database, "MIGRATIONS", migrations)
    assert database.migrate(previous_database) == len(migrations)


def test_web_source_and_channel_code_isolation(session):
    app, admin, path = session
    cid = conversation(admin)
    body = message(cid) | {"source": "qq", "external_message_id": "untrusted"}
    assert admin.get("/healthz").json()["schema_version"] == len(database.MIGRATIONS)
    posted = admin.post("/api/messages", json=body)
    assert posted.status_code == 202
    with database.connect(path, write=True) as conn:
        row = conn.execute(
            "SELECT source,external_message_id FROM messages WHERE id = ?", (posted.json()["message_id"],)
        ).fetchone()
        assert tuple(row) == ("web", None)
        conn.execute(
            """INSERT INTO pairing_codes(digest,user_id,expires_at,kind,scope)
               VALUES(?,1,unixepoch()+60,'channel','qq')""",
            (digest("test-channel-code"),),
        )
    with closing(TestClient(app)) as peer:
        assert peer.post(
            "/api/devices/pair", json={"name": "peer", "code": "test-channel-code"}
        ).status_code == 400
        real_code = admin.post("/api/pairing-codes").json()["code"]
        assert peer.post("/api/devices/pair", json={"name": "peer", "code": real_code}).status_code == 201
    with database.connect(path) as conn:
        assert conn.execute(
            "SELECT used_at FROM pairing_codes WHERE digest=?", (digest("test-channel-code"),)
        ).fetchone()[0] is None
