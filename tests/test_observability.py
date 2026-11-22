from contextlib import closing
from threading import Event

from fastapi.testclient import TestClient

from server import rate_limit
from server.database import connect, migrate
from server.replies import claim, finish

from conftest import conversation, message, pair
from test_worker_and_migration import seed_message, wait_for_message


def test_token_bucket_recovers_and_limits_each_device(session, monkeypatch):
    now = 100.0
    monkeypatch.setattr(rate_limit, "monotonic", lambda: now)
    app, admin, _ = session
    cid = conversation(admin)
    for i in range(30):
        assert admin.post("/api/messages", json=message(cid, key=str(i))).status_code == 202
    rejected = admin.post("/api/messages", json=message(cid, key="overflow"))
    assert rejected.status_code == 429
    assert rejected.headers["Retry-After"] == "2"
    assert admin.post("/api/messages", json=message(cid, key="29")).status_code == 202
    _, cookie = pair(admin)
    with closing(TestClient(app, headers={"Cookie": cookie})) as peer:
        assert peer.post("/api/messages", json=message(cid, key="peer")).status_code == 202
    now += 2
    assert admin.post("/api/messages", json=message(cid, key="overflow")).status_code == 202


def test_conversation_cap_keeps_existing_history(harness):
    with harness(max_user_messages=1) as (_, client, _):
        cid = conversation(client)
        first = client.post("/api/messages", json=message(cid)).json()["message_id"]
        wait_for_message(client, cid, first, "completed")
        rejected = client.post("/api/messages", json=message(cid, key="second"))
        assert rejected.status_code == 409 and "上限" in rejected.json()["detail"]
        assert client.post("/api/messages", json=message(cid)).json()["message_id"] == first
        history = client.get(f"/api/conversations/{cid}/history").json()["messages"]
        assert len(history) == 2
        assert history[0]["message_id"] == first
        assert history[1]["reply_to_message_id"] == first


def test_logs_use_route_templates_and_health_reports_backlog(harness, caplog):
    release = Event()

    def generate(_):
        assert release.wait(5)
        return "private-model-reply"

    with harness(generate) as (_, client, _):
        cid = conversation(client)
        cookie = client.cookies.get("priestess_device")
        caplog.clear()
        try:
            response = client.post("/api/messages?key=private-query", json=message(cid, text="private-body"),
                                   headers={"Authorization": "Bearer private-key"})
            mid = response.json()["message_id"]
            health = client.get("/healthz").json()
            assert health["job_backlog"] == 1 and health["last_event_id"] >= 1
        finally:
            release.set()
        wait_for_message(client, cid, mid, "completed")
        health = client.get("/healthz").json()
        assert health["job_backlog"] == 0 and health["last_event_id"] >= 3
        assert "method=POST path=/api/messages status=202 elapsed_ms=" in caplog.text
        assert f"message_id={mid} source=web status=pending" in caplog.text
        assert f"message_id={mid} source=web attempt=1 status=completed" in caplog.text
        assert "model_ms=" in caplog.text
        for secret in (cookie, "private-key", "private-body", "private-query", "private-model-reply"):
            assert secret not in caplog.text


def expire(database):
    with connect(database, write=True) as conn:
        conn.execute("UPDATE jobs SET lease_expires_at = unixepoch() - 1 WHERE id = 1")


def test_late_completion_before_takeover_is_saved(tmp_path, caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    db = tmp_path / "late.db"
    migrate(db)
    seed_message(db)
    job = claim(db)
    expire(db)
    finish(db, job, "late reply", model_ms=1500)
    assert "status=completed late=True model_ms=1500" in caplog.text
    assert claim(db) is None
    with connect(db) as conn:
        assert conn.execute("SELECT body FROM messages WHERE role='assistant'").fetchone()[0] == "late reply"


def test_old_completion_cannot_write_after_takeover(tmp_path, caplog):
    caplog.set_level("INFO", logger="uvicorn.error")
    db = tmp_path / "stale.db"
    migrate(db)
    seed_message(db)
    old = claim(db)
    expire(db)
    new = claim(db)
    finish(db, old, "stale reply")
    with connect(db) as conn:
        assert conn.execute("SELECT status FROM jobs").fetchone()[0] == "running"
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE role='assistant'").fetchone()[0] == 0
    finish(db, new, "current reply")
    assert "attempt=2 status=running reclaimed=True" in caplog.text
    assert "attempt=1 status=stale_completion" in caplog.text
    with connect(db) as conn:
        assert [row[0] for row in conn.execute("SELECT body FROM messages WHERE role='assistant'")] == [
            "current reply"
        ]
