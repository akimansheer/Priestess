import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from server.database import MIGRATIONS, connect, migrate
from server.replies import claim, finish, fixed_reply, process_next

from conftest import conversation, message


def wait_for_message(client, cid, mid, status):
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        history = client.get(f"/api/conversations/{cid}/history").json()["messages"]
        if any(row["message_id"] == mid and row["status"] == status for row in history):
            return history
        time.sleep(0.02)
    raise AssertionError(f"Message {mid} did not reach {status}")


def test_swappable_generator_uses_existing_reply_and_event_contract(harness):
    with harness(lambda turn: f"alternate: {turn.text}") as (_, client, db):
        cid = conversation(client)
        mid = client.post("/api/messages", json=message(cid)).json()["message_id"]
        history = wait_for_message(client, cid, mid, "completed")
        replies = [row for row in history if row["reply_to_message_id"] == mid]
        assert [row["text"] for row in replies] == ["alternate: test message"]
        with connect(db) as conn:
            assert [row[0] for row in conn.execute("SELECT kind FROM events ORDER BY id")] == [
                "message.created", "reply.started", "reply.completed",
            ]


def test_generator_failure_can_retry_original_message(harness):
    attempts = 0

    def generate(turn):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError("simulated provider timeout")
        return fixed_reply(turn)

    with harness(generate) as (_, client, db):
        cid = conversation(client)
        mid = client.post("/api/messages", json=message(cid)).json()["message_id"]
        history = wait_for_message(client, cid, mid, "failed")
        assert [row["text"] for row in history] == ["test message"]
        assert client.post(f"/api/messages/{mid}/retry").status_code == 202
        history = wait_for_message(client, cid, mid, "completed")
        assert len(history) == 2 and history[1]["reply_to_message_id"] == mid
        with connect(db) as conn:
            assert tuple(conn.execute("SELECT status, attempts FROM jobs").fetchone()) == ("completed", 2)
            assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='reply.failed'").fetchone()[0] == 1


def seed_message(path):
    with connect(path, write=True) as conn:
        conn.execute("INSERT INTO users DEFAULT VALUES")
        conn.execute("INSERT INTO devices(user_id, name, credential_digest) VALUES (1, 'device', 'digest')")
        conn.execute("INSERT INTO conversations(user_id) VALUES (1)")
        conn.execute(
            "INSERT INTO messages(conversation_id, device_id, sequence, client_message_id, body) "
            "VALUES (1, 1, 1, 'message', 'original')"
        )
        conn.execute("INSERT INTO jobs(message_id) VALUES (1)")


def test_expired_lease_is_recovered_after_process_exit(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    database = tmp_path / "jobs.db"
    migrate(database)
    seed_message(database)
    result = subprocess.run(
        [sys.executable, "-c",
         "import os,sys; from pathlib import Path; from server.replies import claim; "
         "assert claim(Path(sys.argv[1]), 1) is not None; os._exit(42)",
         os.fspath(database)],
        cwd=Path(__file__).resolve().parents[1], timeout=10,
    )
    assert result.returncode == 42
    with connect(database, write=True) as conn:
        assert tuple(conn.execute("SELECT status, attempts FROM jobs").fetchone()) == ("running", 1)
        conn.execute("UPDATE jobs SET lease_expires_at = unixepoch() - 1")
    recovered = claim(database)
    assert recovered["attempt"] == 2
    finish(database, recovered, "recovered reply")
    finish(database, recovered, "duplicate")
    assert not process_next(database, fixed_reply, 10)
    with connect(database) as conn:
        assert tuple(conn.execute("SELECT status, attempts FROM jobs").fetchone()) == ("completed", 2)
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE reply_to_message_id = 1").fetchone()[0] == 1


def test_migration_preserves_old_data_and_is_repeatable(tmp_path):
    database = tmp_path / "old-v4.db"
    with closing(sqlite3.connect(database)) as conn, conn:
        for migration in MIGRATIONS[:4]:
            for statement in migration:
                conn.execute(statement)
        conn.execute("PRAGMA user_version = 4")
    seed_message(database)
    assert migrate(database) == len(MIGRATIONS)
    assert migrate(database) == len(MIGRATIONS)
    with connect(database) as conn:
        assert conn.execute("SELECT body FROM messages WHERE id = 1").fetchone()[0] == "original"
        assert conn.execute("SELECT avatar_visible FROM devices WHERE id = 1").fetchone()[0] == 0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
