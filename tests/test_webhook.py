import hashlib
import hmac
import json
from contextlib import closing
from time import time

from fastapi.testclient import TestClient

from server.database import connect
from server.webhook import MAX_BODY_BYTES, WebhookSettings
from test_channels import issue

PATH = "/api/channels/webhook/events"
SECRET = b"isolated-test-key-material-for-webhook"


def payload(text, message_id, **overrides):
    return {
        "channel": "webhook", "bot_account_id": "local-test", "sender_ref": "sender",
        "conversation_ref": "original-dm", "external_message_id": message_id, "text": text,
        "is_private": True, "is_self": False, **overrides,
    }


def sign(raw, *, stamp=None, secret=SECRET):
    stamp = str(int(time()) if stamp is None else stamp)
    signature = hmac.new(secret, stamp.encode("ascii") + b"." + raw, hashlib.sha256).hexdigest()
    return {
        "Content-Type": "application/json", "X-Priestess-Timestamp": stamp,
        "X-Priestess-Signature": signature,
    }


def send(client, event, **auth):
    raw = json.dumps(event, ensure_ascii=False).encode("utf-8")
    return client.post(PATH, content=raw, headers=sign(raw, **auth))


def test_webhook_disabled_by_default(session):
    _, client, _ = session
    assert PATH not in client.get("/openapi.json").json()["paths"]
    assert send(client, payload("test", "disabled")).status_code in (404, 405)


def test_webhook_binding_intake_reply_routing_and_replay(harness):
    collected = []
    with harness(webhook=WebhookSettings(SECRET), webhook_collector=collected.append) as (app, admin, db):
        with closing(TestClient(app, client=("127.0.0.1", 12345))) as caller:
            code = issue(admin, "webhook")
            binding = send(caller, payload(f"/绑定 {code}", "bind"))
            assert binding.status_code == 200 and binding.json()["status"] == "bound"
            incoming = payload("hello", "one", conversation_ref="original-dm-1")
            accepted = send(caller, incoming)
            assert accepted.json()["status"] == "accepted"
            assert accepted.json()["reply"]["conversation_ref"] == "original-dm-1"
            assert accepted.json()["reply"]["external_message_id"] == "one"
            assert collected[-1].conversation_ref == "original-dm-1"
            assert collected[-1].external_message_id == "one"
            assert send(caller, incoming).json() == {"status": "duplicate", "event_id": None}
            assert len(collected) == 2
        with connect(db) as conn:
            assert conn.execute("SELECT COUNT(*) FROM channel_events WHERE kind='message'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM messages WHERE role='user'").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_webhook_rejects_tampering_stale_and_remote_requests(harness):
    with harness(webhook=WebhookSettings(SECRET)) as (app, _, db):
        raw = json.dumps(payload("test", "one")).encode()
        with closing(TestClient(app, client=("127.0.0.1", 12345))) as local:
            assert local.post(PATH, content=raw + b" ", headers=sign(raw)).status_code == 401
            assert local.post(PATH, content=raw, headers=sign(raw, secret=b"wrong")).status_code == 401
            assert local.post(PATH, content=raw, headers=sign(raw, stamp=int(time()) - 301)).status_code == 401
            assert local.post(PATH, content=raw, headers=sign(raw, stamp=int(time()) + 301)).status_code == 401
            large = b"x" * (MAX_BODY_BYTES + 1)
            assert local.post(PATH, content=large, headers=sign(large)).status_code == 413
            assert send(local, payload("test", "one", channel="qq")).status_code == 422
            assert send(local, payload("test", "one", bot_account_id="other-bot")).status_code == 422
        with closing(TestClient(app, client=("192.0.2.10", 12345))) as remote:
            headers = sign(raw) | {"X-Forwarded-For": "127.0.0.1"}
            assert remote.post(PATH, content=raw, headers=headers).status_code == 403
        with connect(db) as conn:
            assert conn.execute("SELECT COUNT(*) FROM channel_events").fetchone()[0] == 0


def test_webhook_ignores_groups_self_and_unbound_senders(harness):
    collected = []
    with harness(webhook=WebhookSettings(SECRET), webhook_collector=collected.append) as (app, admin, db):
        code = issue(admin, "webhook")
        with closing(TestClient(app, client=("::1", 12345))) as caller:
            assert send(caller, payload(f"/绑定 {code}", "group", is_private=False)).json()["status"] == "ignored"
            assert send(caller, payload(f"/绑定 {code}", "self", is_self=True)).json()["status"] == "ignored"
            assert send(caller, payload("hello", "unbound")).json()["status"] == "unbound"
            assert send(caller, payload(f"/绑定 {code}", "valid")).json()["status"] == "bound"
        assert len(collected) == 1
        with connect(db) as conn:
            for table in ("jobs", "messages", "deliveries"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
