import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from conftest import add_other_user, pair
from server.channels import ChannelEvent, accept_event
from server.database import MIGRATIONS, connect, migrate
from server.devices import digest


def event(text, reference, *, channel="qq", sender="sender", **flags):
    return ChannelEvent(
        channel=channel, bot_account_id="configured-test-bot", sender_ref=sender,
        conversation_ref=f"dm-{sender}", external_message_id=reference, text=text,
        is_private=flags.get("is_private", True), is_self=flags.get("is_self", False),
    )


def issue(admin, channel="qq"):
    response = admin.post("/api/channels/binding-codes", json={"channel": channel})
    assert response.status_code == 201
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()["code"]


def test_binding_scope_expiry_single_use_and_rebinding(session):
    _, admin, database = session
    code = issue(admin)
    bind = f"/绑定 {code}"
    assert accept_event(database, event(bind, "wechat-wrong", channel="wechat")).status == "invalid_code"
    assert admin.post("/api/devices/pair", json={"code": code, "name": "wrong-type"}).status_code == 400
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = executor.map(
            lambda number: accept_event(database, event(bind, f"bind-{number}", sender=f"sender-{number}")),
            (1, 2),
        )
        assert sorted(result.status for result in results) == ["bound", "invalid_code"]

    original = admin.get("/api/channels/bindings").json()[0]
    assert original["channel"] == "qq" and original["revoked_at"] is None
    assert accept_event(database, event(bind, "used", sender="another")).status == "invalid_code"
    assert admin.delete(f"/api/channels/bindings/{original['id']}").status_code == 204
    assert accept_event(database, event("message after revoke", "revoked", sender=original["sender_ref"])).status == "unbound"
    old = issue(admin)
    with connect(database, write=True) as conn:
        conn.execute("UPDATE pairing_codes SET expires_at=0 WHERE digest=?", (digest(old),))
        assert conn.execute("SELECT text FROM channel_events WHERE kind='binding'").fetchone()[0] is None
    assert accept_event(database, event(f"/绑定 {old}", "expired")).status == "invalid_code"

    new = issue(admin)
    assert accept_event(database, event(f"/绑定 {new}", "new", sender=original["sender_ref"])).status == "bound"
    bindings = admin.get("/api/channels/bindings").json()
    assert len(bindings) == 2 and bindings[0]["revoked_at"] is None and bindings[1]["revoked_at"] is not None


def test_ingress_filters_permissions_and_duplicates(session):
    app, admin, database = session
    code = issue(admin)
    assert accept_event(database, event(f"/绑定 {code}", "group", is_private=False)).status == "ignored"
    assert accept_event(database, event(f"/绑定 {code}", "self", is_self=True)).status == "ignored"
    assert accept_event(database, event("/出现 电脑", "unbound")).status == "unbound"
    assert accept_event(database, event("unbound ordinary message", "unbound-text")).status == "unbound"
    with connect(database) as conn:
        for table in ("messages", "device_actions", "channel_events", "jobs", "deliveries"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert accept_event(database, event(f"/绑定 {code}", "bind")).status == "bound"
    message = event("authorized message", "message")
    assert accept_event(database, message).status == "accepted"
    assert accept_event(database, message).status == "duplicate"
    binding_id = admin.get("/api/channels/bindings").json()[0]["id"]
    _, peer = pair(admin)
    _, other = add_other_user(database)
    with closing(TestClient(app)) as external:
        assert external.get("/api/channels/bindings").status_code == 401
        assert external.get("/api/channels/bindings", headers={"Cookie": peer}).status_code == 403
        assert external.get("/api/channels/bindings", headers={"Cookie": other}).json() == []
        assert external.delete(f"/api/channels/bindings/{binding_id}", headers={"Cookie": other}).status_code == 404
    with connect(database) as conn:
        assert tuple(conn.execute(
            "SELECT text,conversation_ref,external_message_id FROM channel_events WHERE kind='message'"
        ).fetchone()) == ("authorized message", "dm-sender", "message")


def test_binding_and_redemption_roll_back_together(session):
    _, admin, database = session
    code = issue(admin)
    incoming = event(f"/绑定 {code}", "bind")
    with connect(database, write=True) as conn:
        conn.execute("CREATE TRIGGER fail_channel_event BEFORE INSERT ON channel_events "
                     "BEGIN SELECT RAISE(ABORT, 'test write failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        accept_event(database, incoming)
    assert admin.get("/api/channels/bindings").json() == []
    with connect(database, write=True) as conn:
        assert conn.execute("SELECT used_at FROM pairing_codes WHERE digest=?", (digest(code),)).fetchone()[0] is None
        conn.execute("DROP TRIGGER fail_channel_event")
    assert accept_event(database, incoming).status == "bound"


def test_v7_upgrades_without_changing_prior_records(tmp_path):
    database = tmp_path / "prior.db"
    with closing(sqlite3.connect(database)) as conn, conn:
        for migration in MIGRATIONS[:7]:
            for statement in migration:
                conn.execute(statement)
        conn.execute("PRAGMA user_version=7")
        conn.execute("INSERT INTO users DEFAULT VALUES")
        conn.execute("INSERT INTO devices(user_id,name,credential_digest) VALUES(1,'existing','old-digest')")
        conn.execute("INSERT INTO conversations(user_id) VALUES(1)")
        conn.execute("INSERT INTO messages(conversation_id,device_id,sequence,client_message_id,body) "
                     "VALUES(1,1,1,'old','prior history')")
    assert migrate(database) == len(MIGRATIONS)
    with connect(database) as conn:
        assert tuple(conn.execute("SELECT name, credential_digest FROM devices").fetchone()) == ("existing", "old-digest")
        assert conn.execute("SELECT body FROM messages").fetchone()[0] == "prior history"
        assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
