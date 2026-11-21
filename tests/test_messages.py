from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from fastapi.testclient import TestClient

from server import devices
from server.database import connect

from conftest import add_other_user, conversation, message, pair


def test_pairing_code_is_single_use_and_expires(session, monkeypatch):
    app, admin, _ = session
    code = admin.post("/api/pairing-codes").json()["code"]

    def redeem(name, value):
        with closing(TestClient(app)) as peer:
            return peer.post("/api/devices/pair", json={"name": name, "code": value}).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        statuses = list(executor.map(lambda name: redeem(name, code), ("first", "second")))
    assert sorted(statuses) == [201, 400]
    monkeypatch.setattr(devices, "PAIRING_TTL", 0)
    expired = admin.post("/api/pairing-codes").json()["code"]
    assert redeem("expired", expired) == 400


def test_message_idempotency_and_validation(session):
    _, client, database = session
    cid = conversation(client)
    body = message(cid)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(lambda _: client.post("/api/messages", json=body), range(2))
    assert first.status_code == second.status_code == 202
    assert first.json()["message_id"] == second.json()["message_id"]
    assert client.post("/api/messages", json=message(cid, text="different")).status_code == 409
    assert client.post("/api/messages", json=message(cid, text=" \n ")).status_code == 422
    with connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE role = 'user'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'message.created'").fetchone()[0] == 1


def test_conversation_authorization_and_revocation(session):
    app, admin, db = session
    cid = conversation(admin)
    history = f"/api/conversations/{cid}/history"
    peer_id, peer_cookie = pair(admin)
    _, other_cookie = add_other_user(db)
    with closing(TestClient(app)) as anonymous:
        assert anonymous.get(history).status_code == 401
        assert anonymous.post("/api/messages", json=message(cid)).status_code == 401
        assert anonymous.get(history, headers={"Cookie": other_cookie}).status_code == 404
        assert anonymous.post("/api/messages", headers={"Cookie": other_cookie}, json=message(cid)).status_code == 404
        assert anonymous.get(history, headers={"Cookie": peer_cookie}).status_code == 200
        assert admin.delete(f"/api/devices/{peer_id}").status_code == 204
        assert anonymous.get(history, headers={"Cookie": peer_cookie}).status_code == 401


def test_action_acknowledgment_and_authorization(session, monkeypatch):
    from server import actions

    app, admin, db = session
    peer_id, peer_cookie = pair(admin)
    foreign_id, _ = add_other_user(db)
    endpoint = f"/api/devices/{peer_id}/actions"
    assert admin.post(f"/api/devices/{foreign_id}/actions", json={"kind": "show"}).status_code == 404
    with closing(TestClient(app)) as peer:
        headers = {"Cookie": peer_cookie}
        assert peer.post(endpoint, json={"kind": "show"}, headers=headers).status_code == 403
        action_id = admin.post(endpoint, json={"kind": "show"}).json()["action_id"]
        ack = f"/api/actions/{action_id}/ack"
        assert peer.post(ack, headers=headers).json() == {"apply": True, "avatar_visible": True}
        assert peer.post(ack, headers=headers).json() == {"apply": False}
        monkeypatch.setattr(actions, "ACTION_TTL", 0)
        expired = admin.post(endpoint, json={"kind": "hide"}).json()["action_id"]
        assert peer.post(f"/api/actions/{expired}/ack", headers=headers).json() == {"apply": False}
        assert admin.get(f"/api/actions/{expired}").json()["status"] == "expired"
        with connect(db) as conn:
            assert conn.execute("SELECT avatar_visible FROM devices WHERE id = ?", (peer_id,)).fetchone()[0] == 1
