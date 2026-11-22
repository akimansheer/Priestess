import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from fastapi.testclient import TestClient

from conftest import add_other_user, conversation, message, pair
from server.database import MIGRATIONS, connect, migrate
from server.deliveries import RetryableDelivery, claim_delivery, process_delivery, recover_interrupted
from server.webhook import WebhookSettings
from test_channels import event, issue
from test_events import frames
from test_webhook import SECRET, payload, send, sign
from test_worker_and_migration import wait_for_message
from server.channels import accept_event


def bind(database, admin, channel="qq"):
    code = issue(admin, channel)
    assert accept_event(database, event(f"/绑定 {code}", "bind", channel=channel)).status == "bound"


def await_delivery(database, admin, reference):
    result = accept_event(database, event("channel message", reference))
    assert result.status == "accepted"
    cid = conversation(admin)
    with connect(database) as conn:
        mid = conn.execute("SELECT message_id FROM channel_events WHERE id=?", (result.event_id,)).fetchone()[0]
    wait_for_message(admin, cid, mid, "completed")
    with connect(database) as conn:
        return conn.execute("SELECT id FROM deliveries WHERE channel_event_id=?", (result.event_id,)).fetchone()[0]


def test_simulated_channel_shares_history_and_delivers_to_origin(harness):
    with harness(webhook=WebhookSettings(SECRET), generate=lambda turn: f"Reply to {turn.text}") as (app, admin, db):
        cid = conversation(admin)
        _, cookie = pair(admin)
        with closing(TestClient(app, client=("127.0.0.1", 12345))) as caller:
            assert send(caller, payload(f"/绑定 {issue(admin, 'webhook')}", "binding")).json()["status"] == "bound"
            incoming = payload("from simulated channel", "remote-1")

            def submit(_):
                return send(caller, incoming).json()["status"]

            async def observe():
                async with frames(app, cookie) as read:
                    with ThreadPoolExecutor(max_workers=2) as executor:
                        calls = [asyncio.wrap_future(executor.submit(submit, i)) for i in range(2)]
                        assert sorted(await asyncio.gather(*calls)) == ["accepted", "duplicate"]
                    assert "event: message.created" in await read()
                    assert "event: reply.started" in await read()
                    assert "event: reply.completed" in await read()

            admin.portal.call(observe)
            query = {key: incoming[key] for key in
                     ("bot_account_id", "sender_ref", "conversation_ref", "external_message_id")}

            def get_receipt(fields):
                raw = json.dumps(fields).encode()
                return caller.post("/api/channels/webhook/receipts", content=raw, headers=sign(raw))

            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                receipt = get_receipt(query).json()
                if receipt["status"] == "sent":
                    break
                time.sleep(0.05)
            assert receipt["reply"]["text"] == "Reply to from simulated channel"
            assert receipt["reply"]["conversation_ref"] == "original-dm"
            assert receipt["reply"]["external_message_id"] == "remote-1"
            assert get_receipt(query | {"conversation_ref": "wrong"}).status_code == 404
            history = admin.get(f"/api/conversations/{cid}/history").json()["messages"]
            assert [row["text"] for row in history] == ["from simulated channel", "Reply to from simulated channel"]
            web_id = admin.post("/api/messages", json=message(cid)).json()["message_id"]
            wait_for_message(admin, cid, web_id, "completed")
        with connect(db) as conn:
            assert conn.execute("SELECT COUNT(*) FROM channel_events WHERE kind='message'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
            assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 1
            assert tuple(conn.execute(
                "SELECT device_id,source,external_message_id FROM messages WHERE body='from simulated channel'"
            ).fetchone()) == (None, "webhook", "remote-1")


def test_restart_safe_retry_and_manual_reconciliation(session):
    app, admin, database = session
    bind(database, admin)
    pending = await_delivery(database, admin, "retry")
    other = await_delivery(database, admin, "interrupted")
    recorded = []

    def throttled(delivery):
        recorded.append(delivery.id)
        raise RetryableDelivery(30)

    assert process_delivery(database, "qq", "configured-test-bot", throttled)
    with connect(database) as conn:
        row = conn.execute(
            "SELECT status,attempts,next_attempt_at-unixepoch() FROM deliveries WHERE id=?", (pending,)
        ).fetchone()
        assert tuple(row)[:2] == ("pending", 1) and row[2] >= 29
    assert claim_delivery(database, "qq", "configured-test-bot").id == other
    recover_interrupted(database)
    assert not process_delivery(database, "qq", "configured-test-bot", throttled)
    with connect(database, write=True) as conn:
        conn.execute("UPDATE deliveries SET next_attempt_at=0 WHERE id=?", (pending,))
    assert process_delivery(database, "qq", "configured-test-bot", lambda _: "platform-receipt")
    ambiguous = await_delivery(database, admin, "ambiguous")

    def uncertain(_):
        raise TimeoutError

    assert process_delivery(database, "qq", "configured-test-bot", uncertain)
    assert not process_delivery(database, "qq", "configured-test-bot", throttled)
    assert recorded == [pending]
    unknown = admin.get("/api/channels/deliveries").json()
    assert {item["id"] for item in unknown} == {other, ambiguous}
    _, unrelated_cookie = add_other_user(database)
    with closing(TestClient(app, headers={"Cookie": unrelated_cookie})) as nonowner:
        assert nonowner.get("/api/channels/deliveries").json() == []
        assert nonowner.post(f"/api/channels/deliveries/{other}/resolve", json={"status": "sent"}).status_code == 404
    for delivery, status in ((other, "sent"), (ambiguous, "failed")):
        assert admin.post(f"/api/channels/deliveries/{delivery}/resolve", json={"status": status}).json()["status"] == status
    assert admin.get("/api/channels/deliveries").json() == []
    assert not process_delivery(database, "qq", "configured-test-bot", throttled)
    with connect(database) as conn:
        assert [tuple(row) for row in conn.execute("SELECT status,attempts FROM deliveries ORDER BY id")] == [
            ("sent", 2), ("sent", 1), ("failed", 1),
        ]


def test_v8_migration_preserves_jobs_and_reply_references(tmp_path):
    path = tmp_path / "previous.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        for migration in MIGRATIONS[:8]:
            for sql in migration:
                conn.execute(sql)
        conn.execute("PRAGMA user_version=8")
        conn.execute("INSERT INTO users DEFAULT VALUES")
        conn.execute("INSERT INTO devices(user_id,name,credential_digest) VALUES(1,'existing','digest')")
        conn.execute("INSERT INTO conversations(user_id) VALUES(1)")
        conn.execute(
            "INSERT INTO messages(conversation_id,device_id,sequence,client_message_id,body) "
            "VALUES(1,1,1,'first','prior input')"
        )
        conn.execute(
            "INSERT INTO messages(conversation_id,device_id,sequence,client_message_id,body,role,reply_to_message_id) "
            "VALUES(1,1,2,'second','prior reply','assistant',1)"
        )
        conn.execute("INSERT INTO jobs(message_id,status) VALUES(1,'completed')")
    assert migrate(path) == len(MIGRATIONS)
    with connect(path) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT reply_to_message_id FROM messages WHERE id=2").fetchone()[0] == 1
        assert conn.execute("SELECT message_id FROM jobs").fetchone()[0] == 1
