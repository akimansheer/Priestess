import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import threading

from fastapi.testclient import TestClient

from server.event_store import prune, replay
from server.database import connect, migrate
from server.replies import FIXED_REPLY
from server.synthesis import AUDIO_TTL_SECONDS, fixed_synthesis, valid_wav
from server.voice import fixed_transcript
from tests.conftest import add_other_user, conversation, message, pair
from tests.test_events import frames, insert_event
from tests.test_voice import submit, until


def synthesis_path(turn_id):
    return f"/api/voice/transcriptions/{turn_id}/synthesis"


def synthesis_at(client, path, status):
    def lookup():
        response = client.get(path)
        if response.status_code == 404:
            return None
        assert response.status_code == 200
        value = response.json()
        return value if value["status"] == status else None
    return until(lookup)


def history(client, chat):
    return client.get(f"/api/conversations/{chat}/history").json()["messages"]


def test_synthesis_timeout_preserves_text_and_retry_reuses_the_same_reply(harness):
    calls = []

    async def synthesize(text):
        calls.append(text)
        if len(calls) == 1:
            await asyncio.sleep(600)
        return await fixed_synthesis(text)

    with harness(transcribe=fixed_transcript, synthesize=synthesize, synthesis_timeout=3) as (_, client, database):
        chat = conversation(client)
        turn_id = submit(client, chat).json()["turn_id"]
        path = synthesis_path(turn_id)
        running = synthesis_at(client, path, "running")
        spoken = history(client, chat)
        assert len(spoken) == 2
        assert spoken[1]["message_id"] == running["assistant_message_id"]
        assert spoken[1]["text"] == FIXED_REPLY
        assert client.post("/api/messages", json=message(chat, text="并行文字消息")).status_code == 202
        expected_history = until(lambda: rows if len(rows := history(client, chat)) == 4 else None)
        assert client.get(path).json()["status"] == "running"
        failed = synthesis_at(client, path, "failed")
        assert failed["failure_code"] == "synthesis_timeout"
        assert history(client, chat) == expected_history

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _: client.post(path + "/retry"), range(2)))
        assert all(response.status_code == 202 for response in responses)
        assert all(response.json()["synthesis_id"] == failed["synthesis_id"] for response in responses)
        ready = synthesis_at(client, path, "ready")
        assert ready["assistant_message_id"] == failed["assistant_message_id"]
        assert ready["attempts"] == 2 and ready["failure_code"] is None
        assert client.post(path + "/retry").json() == ready
        assert history(client, chat) == expected_history
        with connect(database) as conn:
            [row] = conn.execute("SELECT audio_wav FROM synthesis_jobs").fetchall()
            assert valid_wav(row["audio_wav"])
        assert calls == [FIXED_REPLY, FIXED_REPLY]


def test_synthesis_connection_failure_and_malformed_audio(harness):
    outcomes = iter((ConnectionError("test transport"), True, False))

    async def synthesize(text):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        audio = await fixed_synthesis(text)
        return audio[:-2] if outcome else audio

    with harness(transcribe=fixed_transcript, synthesize=synthesize) as (_, client, database):
        chat = conversation(client)
        path = synthesis_path(submit(client, chat).json()["turn_id"])
        first = synthesis_at(client, path, "failed")
        assert first["failure_code"] == "synthesis_failed"
        before = history(client, chat)
        assert len(before) == 2
        assert client.post(path + "/retry").status_code == 202
        second = synthesis_at(client, path, "failed")
        assert second["failure_code"] == "invalid_audio" and second["attempts"] == 2
        with connect(database) as conn:
            assert conn.execute("SELECT audio_wav FROM synthesis_jobs").fetchone()[0] is None
        assert client.post(path + "/retry").status_code == 202
        done = synthesis_at(client, path, "ready")
        assert done["attempts"] == 3 and done["assistant_message_id"] == first["assistant_message_id"]
        assert history(client, chat) == before


def test_synthesis_interruption_on_restart_and_device_scope(harness):
    first = threading.Event()

    async def synthesize(text):
        if not first.is_set():
            first.set()
            await asyncio.sleep(600)
        return await fixed_synthesis(text)

    with harness(transcribe=fixed_transcript, synthesize=synthesize) as (app, client, database):
        chat = conversation(client)
        initiator, cookie = pair(client)
        _, other = add_other_user(database)
        admin_cookies = dict(client.cookies)
        with closing(TestClient(app, headers={"Cookie": cookie})) as source:
            path = synthesis_path(submit(source, chat).json()["turn_id"])
            before = synthesis_at(source, path, "running")
            assert first.wait(2)
        for headers in ({}, {"Cookie": other}):
            assert client.get(path, headers=headers).status_code == 404
            assert client.post(path + "/retry", headers=headers).status_code == 404

    with TestClient(app, headers={"Cookie": cookie}) as source:
        failed = synthesis_at(source, path, "failed")
        assert failed["assistant_message_id"] == before["assistant_message_id"]
        assert failed["failure_code"] == "synthesis_interrupted"
        assert source.post(path + "/retry").status_code == 202
        assert synthesis_at(source, path, "ready")["attempts"] == 2
        with closing(TestClient(app, cookies=admin_cookies)) as admin:
            assert admin.delete(f"/api/devices/{initiator}").status_code == 204
        assert source.get(path).status_code == 401
        assert source.post(path + "/retry").status_code == 401


def test_synthesis_defaults_to_disabled(harness):
    with harness(transcribe=fixed_transcript) as (_, client, database):
        chat = conversation(client)
        path = synthesis_path(submit(client, chat).json()["turn_id"])
        until(lambda: len(history(client, chat)) == 2)
        assert client.get(path).status_code == 404
        with connect(database) as conn:
            assert conn.execute("SELECT COUNT(*) FROM synthesis_jobs").fetchone()[0] == 0


def test_synthesis_delivery_is_targeted_live_replayed_authenticated_and_expires(harness):
    release = threading.Event()

    async def synthesize(text):
        assert await asyncio.to_thread(release.wait, 5)
        return await fixed_synthesis(text)

    with harness(transcribe=fixed_transcript, synthesize=synthesize) as (app, admin, database):
        chat = conversation(admin)
        target, cookie = pair(admin, "source")
        peer, peer_cookie = pair(admin, "peer")
        _, other_cookie = add_other_user(database)
        source_headers = {"Cookie": cookie}
        turn = submit(admin, chat, Cookie=cookie).json()["turn_id"]
        path = synthesis_path(turn)
        download = path + "/audio"
        with closing(TestClient(app, headers=source_headers)) as source:
            synthesis_at_source = synthesis_at(source, path, "running")
        assert admin.get(download, headers=source_headers).status_code == 409
        with connect(database) as conn:
            cursor = conn.execute("SELECT MAX(id) FROM events").fetchone()[0]

        async def verify_events():
            async with frames(app, cookie, after=cursor) as source, frames(app, peer_cookie, after=cursor) as other:
                release.set()
                event = await source()
                assert "event: voice.ready\n" in event
                sentinel = insert_event(database, chat, "test.sentinel")
                app.state.events.wake()
                assert await other() == f"id: {sentinel}\nevent: test.sentinel\ndata: {{}}\n\n"
            async with frames(app, cookie, last_event_id=cursor) as read:
                assert await read() == event
            return json.loads(event.split("data: ", 1)[1])

        event = admin.portal.call(verify_events)
        assert event["audio_url"] == download
        assert event["voice_turn_id"] == turn
        assert event["synthesis_id"] == synthesis_at_source["synthesis_id"]
        assert event["assistant_message_id"] == synthesis_at_source["assistant_message_id"]
        status = admin.get(path, headers=source_headers).json()
        assert status["expires_at"] == event["expires_at"] == status["updated_at"] + AUDIO_TTL_SECONDS
        assert status["audio_url"] == download
        response = admin.get(download, headers=source_headers)
        assert response.status_code == 200 and response.headers["Content-Type"] == "audio/wav"
        assert response.headers["Cache-Control"] == "private, no-store" and valid_wav(response.content)
        assert admin.get(download).status_code == 404
        for denied_cookie in (peer_cookie, other_cookie):
            assert admin.get(download, headers={"Cookie": denied_cookie}).status_code == 404
        with closing(TestClient(app)) as anonymous:
            assert anonymous.get(download).status_code == 401

        with connect(database, write=True) as conn:
            conn.execute("UPDATE synthesis_jobs SET expires_at=unixepoch()")
            conn.execute("UPDATE events SET expires_at=unixepoch() WHERE kind='voice.ready'")
        assert admin.get(download, headers=source_headers).status_code == 410
        assert admin.get(path, headers=source_headers).json()["status"] == "expired"
        assert admin.post(path + "/retry", headers=source_headers).json()["audio_url"] is None
        assert all(row["kind"] != "voice.ready" for row in replay(database, 1, target, cursor)[1])
        assert all(row["kind"] != "voice.ready" for row in replay(database, 1, peer, cursor)[1])
        prune(database)
        with connect(database) as conn:
            assert conn.execute("SELECT audio_wav FROM synthesis_jobs").fetchone()[0] is None
        assert admin.get(download, headers=source_headers).status_code == 410
        assert admin.delete(f"/api/devices/{target}").status_code == 204
        assert admin.get(download, headers=source_headers).status_code == 401
        assert replay(database, 1, target, cursor) == ("device.revoked", [])


def test_v20_ready_audio_keeps_remaining_lifetime_after_migration(harness):
    with harness(transcribe=fixed_transcript, synthesize=fixed_synthesis) as (_, source, database):
        turn_id = submit(source, conversation(source)).json()["turn_id"]
        path = synthesis_path(turn_id)
        original = synthesis_at(source, path, "ready")
        with connect(database, write=True) as conn:
            conn.execute("DELETE FROM events WHERE kind='voice.ready'")
            conn.execute("DROP INDEX synthesis_jobs_expiry")
            conn.execute("ALTER TABLE synthesis_jobs DROP COLUMN expires_at")
            conn.execute("PRAGMA user_version=20")
        assert migrate(database) == 21
        assert source.get(path).json() == original
        assert valid_wav(source.get(original["audio_url"]).content)
