import asyncio
from contextlib import asynccontextmanager

from server import events
from server.database import connect

from conftest import conversation, pair


@asynccontextmanager
async def frames(app, cookie, after=0, last_event_id=None):
    incoming = asyncio.Queue()
    outgoing = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": b"", "more_body": False})
    headers = [(b"cookie", cookie.encode())]
    if last_event_id is not None:
        headers.append((b"last-event-id", str(last_event_id).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "GET", "path": "/api/events",
        "query_string": f"after={after}".encode(), "headers": headers,
    }
    task = asyncio.create_task(app(scope, incoming.get, outgoing.put))

    async def next_frame():
        frame = await asyncio.wait_for(outgoing.get(), timeout=3)
        return frame.get("body", b"").decode()

    try:
        response = await asyncio.wait_for(outgoing.get(), timeout=3)
        assert response["status"] == 200
        assert "retry:" in await next_frame()
        yield next_frame
    finally:
        incoming.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(task, timeout=3)


def insert_event(db, cid, kind):
    with connect(db, write=True) as conn:
        return conn.execute(
            "INSERT INTO events(user_id, conversation_id, kind, payload) VALUES (1, ?, ?, '{}')",
            (cid, kind),
        ).lastrowid


def test_sse_replay_and_stale_cursor(session, monkeypatch):
    app, admin, db = session
    cid = conversation(admin)
    _, cookie = pair(admin)
    first = insert_event(db, cid, "message.created")

    async def run():
        async with frames(app, cookie) as read:
            assert f"id: {first}\n" in await read()
        second = insert_event(db, cid, "reply.completed")
        async with frames(app, cookie, last_event_id=first) as read:
            assert f"id: {second}\nevent: reply.completed" in await read()
        monkeypatch.setattr(events, "REPLAY_LIMIT", 1)
        async with frames(app, cookie) as read:
            assert "event: stream.reset" in await read()

    asyncio.run(run())


def test_sse_target_filter_and_revocation(session, monkeypatch):
    monkeypatch.setattr(events, "POLL_SECONDS", 0.01)
    app, admin, db = session
    cid = conversation(admin)
    target, cookie = pair(admin)
    admin_cookie = f"priestess_device={admin.cookies.get('priestess_device')}"
    assert admin.post(f"/api/devices/{target}/actions", json={"kind": "show"}).status_code == 202
    broadcast = insert_event(db, cid, "message.created")

    async def run():
        async with frames(app, admin_cookie) as read:
            assert f"id: {broadcast}\nevent: message.created" in await read()
        async with frames(app, cookie) as read:
            assert "event: device.action" in await read()
            assert "event: message.created" in await read()
            assert admin.delete(f"/api/devices/{target}").status_code == 204
            assert "event: device.revoked" in await read()
            assert await read() == ""

    asyncio.run(run())
