import asyncio
from datetime import UTC, datetime

from conftest import add_other_user, conversation, pair
from server.database import connect
from server.role_state import read_role_state
from test_events import frames


def settings(**changes):
    return {
        "mood": "happy", "timezone": "Asia/Shanghai", "rest_start": "23:00", "rest_end": "07:00",
    } | changes


def test_role_state_is_user_scoped_and_replays_after_disconnect(session):
    app, admin, database = session
    chat = conversation(admin)
    _, peer = pair(admin)
    _, other = add_other_user(database)
    admin_cookie = f"priestess_device={admin.cookies.get('priestess_device')}"
    initial = admin.get(f"/api/conversations/{chat}/history").json()
    assert initial["role_state"]["mood"] == "calm"
    assert admin.get("/api/role-state", headers={"Cookie": peer}).json()["revision"] == 0
    assert admin.put("/api/role-state", headers={"Cookie": peer}, json=settings()).status_code == 403

    async def run():
        async with frames(app, admin_cookie, after=initial["event_cursor"]) as first:
            async with frames(app, peer, after=initial["event_cursor"]) as second:
                response = await asyncio.to_thread(admin.put, "/api/role-state", json=settings())
                assert response.json()["revision"] == 1
                assert "event: role_state.changed" in await first()
                peer_frame = await second()
                assert "event: role_state.changed" in peer_frame
                cursor = peer_frame.splitlines()[0].split()[1]
            response = await asyncio.to_thread(admin.put, "/api/role-state", json=settings(mood="tired"))
            assert response.json()["revision"] == 2
            assert "event: role_state.changed" in await first()
            async with frames(app, peer, last_event_id=cursor) as recovered:
                assert '"revision": 2' in await recovered()

    admin.portal.call(run)
    latest = admin.get(f"/api/conversations/{chat}/history", headers={"Cookie": peer}).json()["role_state"]
    assert latest["mood"] == "tired" and latest["revision"] == 2
    assert admin.get("/api/role-state", headers={"Cookie": other}).json()["mood"] == "calm"
    with connect(database) as conn:
        assert conn.execute("SELECT COUNT(DISTINCT user_id) FROM events WHERE kind='role_state.changed'").fetchone()[0] == 1


def test_local_date_and_rest_span_in_two_zones(session):
    _, admin, database = session
    _, other = add_other_user(database)
    assert admin.put("/api/role-state", json=settings()).status_code == 200
    assert admin.put("/api/role-state", headers={"Cookie": other},
                     json=settings(timezone="America/New_York")).status_code == 200
    with connect(database) as conn:
        shanghai, new_york = [row["id"] for row in conn.execute("SELECT id FROM users ORDER BY id")]
        at = datetime(2026, 11, 23, 16, 10, tzinfo=UTC)
        local = read_role_state(conn, shanghai, moment=at)
        remote = read_role_state(conn, new_york, moment=at)
        assert (local["local_date"], local["local_time"], local["resting"]) == ("2026-11-24", "00:10", True)
        assert (remote["local_date"], remote["local_time"], remote["resting"]) == ("2026-11-23", "11:10", False)
        for hour, minute, resting in [(14, 59, False), (15, 0, True), (22, 59, True), (23, 0, False)]:
            at = datetime(2026, 11, 23, hour, minute, tzinfo=UTC)
            assert read_role_state(conn, shanghai, moment=at)["resting"] is resting
        for hour in (5, 6):  # New York repeats 01:30 when daylight saving time ends.
            at = datetime(2026, 11, 1, hour, 30, tzinfo=UTC)
            state = read_role_state(conn, new_york, moment=at)
            assert state["local_time"] == "01:30" and state["resting"]


def test_invalid_settings_leave_previous_state_untouched(session):
    _, admin, _ = session
    assert admin.put("/api/role-state", json=settings(timezone="Mars/Invalid")).status_code == 422
    assert admin.put("/api/role-state", json=settings(rest_start="24:00")).status_code == 422
    assert admin.put("/api/role-state", json=settings(rest_end=None)).status_code == 422
    assert admin.put("/api/role-state", json=settings(rest_end="23:00")).status_code == 422
    assert admin.get("/api/role-state").json()["revision"] == 0
    updated = admin.put("/api/role-state", json=settings(rest_start=None, rest_end=None)).json()
    assert updated["revision"] == 1
    assert updated["rest_start"] is None and updated["rest_end"] is None and not updated["resting"]
