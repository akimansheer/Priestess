import asyncio
import time
from contextlib import AsyncExitStack, asynccontextmanager

from server import event_store, events
from server.database import connect

from conftest import add_other_user, conversation, message, pair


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
        monkeypatch.setattr(event_store, "RETAIN_COUNT", 1)
        event_store.prune(db)
        async with frames(app, cookie) as read:
            assert "event: stream.reset" in await read()

    admin.portal.call(run)


def test_sse_target_filter_and_revocation(session, monkeypatch):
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
            revoked = await asyncio.to_thread(admin.delete, f"/api/devices/{target}")
            assert revoked.status_code == 204
            assert "event: device.revoked" in await read()
            assert await read() == ""

    admin.portal.call(run)


def test_live_wake_under_one_second_and_shared_idle_read(session, monkeypatch):
    app, admin, _ = session
    cid = conversation(admin)
    cookies = [pair(admin, f"peer-{i}")[1] for i in range(10)]
    reads = 0
    original = events.read_live_batch

    def counted(*args):
        nonlocal reads
        reads += 1
        return original(*args)

    monkeypatch.setattr(events, "read_live_batch", counted)
    assert events.POLL_SECONDS >= 2

    async def idle_reads(count):
        async with AsyncExitStack() as stack:
            for cookie in cookies[:count]:
                await stack.enter_async_context(frames(app, cookie))
            before = reads
            await asyncio.sleep(events.POLL_SECONDS + 0.2)
            return reads - before

    async def run():
        one = await idle_reads(1)
        ten = await idle_reads(10)
        assert 1 <= one <= 2 and 1 <= ten <= 2
        async with frames(app, cookies[0]) as read:
            start = time.monotonic()
            response = await asyncio.to_thread(admin.post, "/api/messages", json=message(cid))
            assert response.status_code == 202
            assert "event: message.created" in await read()
            assert time.monotonic() - start < 1

    admin.portal.call(run)


def test_retention_preserves_pending_work_and_watermark(session, monkeypatch):
    app, admin, db = session
    cid = conversation(admin)
    target, cookie = pair(admin)
    add_other_user(db)
    monkeypatch.setattr(event_store, "RETAIN_COUNT", 1)
    with connect(db, write=True) as conn:
        conn.execute("INSERT INTO conversations(user_id) VALUES(2)")
        conn.execute(
            """INSERT INTO messages(conversation_id,device_id,sequence,client_message_id,body)
               VALUES(?,1,1,'pending','pending task')""", (cid,),
        )
        conn.execute("INSERT INTO jobs(message_id,status) VALUES(1,'running')")
        conn.execute(
            "UPDATE jobs SET lease_expires_at=unixepoch()+3600 WHERE message_id=1"
        )
        conn.execute(
            """INSERT INTO device_actions(device_id,kind,expires_at)
               VALUES(?,'show',unixepoch()+3600)""", (target,),
        )

        def write_event(kind, payload, age=0, user=1, device=None):
            return conn.execute(
                """INSERT INTO events(user_id,conversation_id,kind,payload,created_at,target_device_id)
                   VALUES(?,?,?,?,unixepoch()-?,?)""",
                (user, cid if user == 1 else cid + 1, kind, payload, age, device),
            ).lastrowid

        protected_job = write_event("message.created", '{"message_id":1}', event_store.RETAIN_SECONDS + 1)
        protected_action = write_event("device.action", '{"action_id":1}', event_store.RETAIN_SECONDS + 1,
                                       device=target)
        older_count = write_event("reply.completed", "{}")
        kept = write_event("reply.completed", "{}")
        other = write_event("reply.completed", "{}", user=2)
    event_store.prune(db)
    with connect(db) as conn:
        assert [row[0] for row in conn.execute("SELECT id FROM events ORDER BY id")] == [
            protected_job, protected_action, kept, other,
        ]
        assert event_store.bounds(conn, 1) == (older_count, kept)
        assert event_store.bounds(conn, 2) == (0, other)

    with connect(db, write=True) as conn:
        conn.execute("UPDATE jobs SET status='completed'")
        conn.execute("UPDATE device_actions SET executed_at=unixepoch()")
        conn.execute("UPDATE events SET created_at=0 WHERE user_id=1")
    event_store.prune(db)
    snapshot = admin.get(f"/api/conversations/{cid}/history").json()
    assert snapshot["event_cursor"] == kept
    assert not snapshot["actions"]

    async def run():
        async with frames(app, cookie, after=earlier) as read:
            assert "event: stream.reset" in await read()

    earlier = kept - 1
    admin.portal.call(run)


def test_slow_subscriber_closes_without_blocking_other_devices(session, monkeypatch):
    app, admin, db = session
    cid = conversation(admin)
    _, cookie = pair(admin)
    monkeypatch.setattr(events, "QUEUE_SIZE", 1)
    insert_event(db, cid, "message.created")
    second = insert_event(db, cid, "reply.completed")

    async def run():
        dispatcher = app.state.events
        with dispatcher.subscribe(1, 1) as slow:
            await dispatcher.dispatch()
            assert slow.queue.get_nowait() == "close"
        async with frames(app, cookie, last_event_id=second - 1) as read:
            assert f"id: {second}\nevent: reply.completed" in await read()

    admin.portal.call(run)
