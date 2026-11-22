import sqlite3
from contextlib import closing
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import conversation, pair
from server.app import create_app
from server.database import connect, migrate
from server.maintenance import DatabaseInUse, backup_daily, database_lock, promote_device


def test_offline_recovery_preserves_existing_pairing_and_history(session, monkeypatch):
    app, admin, database = session
    cid = conversation(admin)
    peer_id, cookie = pair(admin)
    history = f"/api/conversations/{cid}/history"
    with connect(database, write=True) as conn:
        conn.execute(
            """INSERT INTO messages(conversation_id,device_id,sequence,client_message_id,body)
               VALUES(?,1,1,'maintenance-test','old history')""",
            (cid,),
        )
    peer = TestClient(app, headers={"Cookie": cookie})
    with closing(peer):
        assert peer.get("/api/devices").status_code == 403
        monkeypatch.setattr("builtins.input", lambda _: "")
        with pytest.raises(ValueError, match="Recovery canceled"):
            promote_device(database, "peer")
        assert peer.get("/api/devices").status_code == 403
        with database_lock(database):
            with pytest.raises(DatabaseInUse):
                promote_device(database, "peer")
        monkeypatch.setattr("builtins.input", lambda _: "peer")
        promote_device(database, "peer")
        assert {device["id"] for device in peer.get("/api/devices").json()} == {1, peer_id}
        assert peer.get(history).json()["messages"][0]["text"] == "old history"
        assert admin.delete(f"/api/devices/{peer_id}").status_code == 204
        with pytest.raises(ValueError, match="No active device"):
            promote_device(database, "peer")


def test_daily_backup_is_consistent_unique_and_rotated(tmp_path):
    db = tmp_path / "test.db"
    directory = tmp_path / "backup"
    migrate(db)
    with connect(db, write=True) as conn:
        conn.execute("INSERT INTO app_settings VALUES ('before','initial')")
    first = date(2026, 11, 1)
    backup_daily(db, directory, first)
    with connect(db, write=True) as conn:
        conn.execute("UPDATE app_settings SET value='changed'")
    backup_daily(db, directory, first)
    copies = list(directory.iterdir())
    assert len(copies) == 1
    with closing(sqlite3.connect(copies[0])) as snapshot:
        assert snapshot.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert snapshot.execute("SELECT value FROM app_settings").fetchone()[0] == "initial"
    for days in range(1, 8):
        backup_daily(db, directory, first + timedelta(days=days))
    assert sorted(path.name for path in directory.iterdir()) == [
        f"test.db.2026-11-{day:02d}.backup" for day in range(2, 9)
    ]


def test_startup_backup_error_does_not_block_app(tmp_path, caplog):
    frontend = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "index.html").write_text("test", encoding="utf-8")
    blocked = tmp_path / "not-a-directory"
    blocked.touch()
    app = create_app(tmp_path / "test.db", frontend=frontend, backup_directory=blocked)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert "Daily SQLite backup failed" in caplog.text
