from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from threading import Event
from time import monotonic, sleep
import wave

import pytest
from fastapi.testclient import TestClient

from server import voice
from server.database import connect
from server.deepseek import DeepSeek
from server.replies import fixed_reply
from tests.conftest import add_other_user, conversation, message, pair


URL = "/api/voice/transcriptions"


def wav(sample=b"\x01\x00", *, frames=320, rate=16000):
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(sample * frames)
    return output.getvalue()


def submit(client, chat, key="recording", audio=None, **headers):
    return client.post(
        URL, params={"conversation_id": chat, "recording_id": key},
        content=wav() if audio is None else audio, headers={"Content-Type": "audio/wav", **headers},
    )


def turn_status(client, turn_id, **headers):
    response = client.get(f"{URL}/{turn_id}", headers=headers)
    assert response.status_code == 200
    return response.json()


def until(check):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        result = check()
        if result:
            return result
        sleep(0.02)
    pytest.fail("Timed out waiting for voice acceptance condition")


def terminal(client, turn_id, **headers):
    def check():
        turn = turn_status(client, turn_id, **headers)
        return turn if turn["status"] in ("completed", "failed") else None
    return until(check)


def test_voice_stages_and_text_worker_are_independent(harness, monkeypatch):
    transcribing = Event()
    processing = Event()
    allow_transcription = Event()
    allow_completion = Event()
    original = voice.advance_turn

    def transcribe(pcm):
        transcribing.set()
        assert allow_transcription.wait(10)
        return voice.fixed_transcript(pcm)

    def advance(*args, **kwargs):
        result = original(*args, **kwargs)
        if args[3] == "processing_text":
            processing.set()
            assert allow_completion.wait(10)
        return result

    monkeypatch.setattr(voice, "advance_turn", advance)
    with harness(transcribe=transcribe) as (_, client, database):
        chat = conversation(client)
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first, duplicate = executor.map(lambda _: submit(client, chat), range(2))
            assert first.status_code == duplicate.status_code == 202
            turn = first.json()
            assert turn["turn_id"] == duplicate.json()["turn_id"]
            assert transcribing.wait(5)
            assert turn_status(client, turn["turn_id"])["status"] == "transcribing"
            pending = submit(client, chat, "other").json()
            assert turn_status(client, pending["turn_id"])["status"] == "pending"
            posted = client.post("/api/messages", json=message(chat))
            assert posted.status_code == 202

            def text_replied():
                with connect(database) as conn:
                    return conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2

            until(text_replied)
            allow_transcription.set()
            assert processing.wait(5)
            assert turn_status(client, turn["turn_id"])["status"] == "processing_text"
        finally:
            allow_transcription.set()
            allow_completion.set()
        completed = terminal(client, turn["turn_id"])
        assert completed["status"] == "completed"
        assert completed["transcript"] == voice.fixed_transcript(b"")
        assert completed["message_id"] is not None
        assert completed["transcription_ms"] >= 0
        second = terminal(client, pending["turn_id"])
        assert second["status"] == "completed"
        assert second["message_id"] != completed["message_id"]
        with connect(database) as conn:
            assert conn.execute("SELECT COUNT(*) FROM messages WHERE source='voice' AND role='user'").fetchone()[0] == 2
        assert submit(client, chat).json() == completed
        assert submit(client, chat, audio=wav(b"\x02\x00")).status_code == 409


def test_voice_validates_audio_and_device_scope(harness):
    with harness(transcribe=voice.fixed_transcript) as (app, client, database):
        chat = conversation(client)
        device_id, peer_cookie = pair(client)
        _, other_cookie = add_other_user(database)
        with closing(TestClient(app)) as peer:
            assert submit(peer, chat).status_code == 401
            assert submit(peer, chat, Cookie=other_cookie).status_code == 404
            turn_id = submit(client, chat).json()["turn_id"]
            assert peer.get(f"{URL}/{turn_id}", headers={"Cookie": peer_cookie}).status_code == 404
            assert submit(peer, chat, Cookie=peer_cookie).json()["turn_id"] != turn_id
            with connect(database, write=True) as conn:
                conn.execute("UPDATE devices SET revoked_at=unixepoch() WHERE id=?", (device_id,))
            assert submit(peer, chat, Cookie=peer_cookie).status_code == 401
        assert submit(client, chat, audio=wav(rate=48000)).status_code == 415
        assert submit(client, chat, audio=wav()[:-2]).status_code == 415
        assert submit(client, chat, audio=b"not a wav").status_code == 415
        assert submit(client, chat, audio=wav(frames=480001)).status_code == 413
        assert submit(client, chat, audio=b"x" * (voice.MAX_WAV_BYTES + 1)).status_code == 413
        silence = submit(client, chat, "silent", wav(b"\x00\x00")).json()
        assert terminal(client, silence["turn_id"])["failure_code"] == "empty_audio"


def test_voice_recovery_after_restart(harness):
    with harness(transcribe=voice.fixed_transcript) as (app, client, database):
        chat = conversation(client)
        done = terminal(client, submit(client, chat).json()["turn_id"])
        cookies = dict(client.cookies)
        with connect(database, write=True) as conn:
            device = conn.execute("SELECT id FROM devices").fetchone()[0]
            interrupted_ids = [
                conn.execute(
                    """INSERT INTO voice_turns(device_id, conversation_id, recording_id, audio_sha256, status)
                       VALUES (?, ?, ?, ?, ?)""",
                    (device, chat, status, sha256(wav()).hexdigest(), status),
                ).lastrowid
                for status in ("pending", "transcribing", "processing_text")
            ]

    with TestClient(app, cookies=cookies) as restarted:
        for turn_id in interrupted_ids:
            turn = turn_status(restarted, turn_id)
            assert (turn["status"], turn["failure_code"]) == ("failed", "rerecord_required")
        assert turn_status(restarted, done["turn_id"]) == done
        assert submit(restarted, chat).json() == done
        retried = submit(restarted, chat, "pending").json()
        assert retried["turn_id"] == interrupted_ids[0]
        assert (retried["failure_code"], retried["message_id"]) == ("rerecord_required", None)
        assert terminal(restarted, submit(restarted, chat, "new-recording").json()["turn_id"])["status"] == "completed"
        with connect(database) as conn:
            assert conn.execute("SELECT COUNT(*) FROM messages WHERE role='user'").fetchone()[0] == 2


def test_voice_transcriber_errors_do_not_stop_worker(harness):
    def transcribe(pcm):
        if pcm.startswith(b"\x01"):
            raise TimeoutError()
        return voice.fixed_transcript(pcm)

    with harness(transcribe=transcribe) as (_, client, database):
        chat = conversation(client)
        first = submit(client, chat).json()
        assert terminal(client, first["turn_id"])["failure_code"] == "transcription_timeout"
        next_turn = submit(client, chat, "retry", wav(b"\x02\x00")).json()
        done = terminal(client, next_turn["turn_id"])
        assert done["status"] == "completed"
        with connect(database) as conn:
            assert [row["id"] for row in conn.execute("SELECT id FROM messages WHERE role='user'")] == [done["message_id"]]


def test_voice_is_disabled_by_default(session):
    _, client, _ = session
    assert submit(client, conversation(client)).status_code == 503


def test_voice_does_not_queue_punctuation_only_transcript(harness):
    with harness(transcribe=lambda _: "。！") as (_, client, database):
        chat = conversation(client)
        turn = submit(client, chat).json()
        result = terminal(client, turn["turn_id"])
        assert (result["status"], result["failure_code"], result["message_id"]) == (
            "failed", "empty_transcript", None,
        )
        with connect(database) as conn:
            assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_voice_message_reply_and_nickname_are_shared_across_devices(harness):
    nickname_request = "以后叫我星禾。"
    next_question = "你现在怎么称呼我？"
    local_context_builder = DeepSeek("unused-test-key")

    def generate(turn):
        if turn.text == next_question:
            context = local_context_builder.messages(turn)[0]["content"]
            assert '"nickname": "星禾"' in context
            return "星禾，你好。"
        return fixed_reply(turn)

    with harness(generate=generate, transcribe=lambda _: nickname_request) as (app, web, _):
        chat = conversation(web)
        _, phone_cookie = pair(web, "phone")
        with closing(TestClient(app)) as phone:
            # The first response is ignored, as after a lost connection.
            assert submit(phone, chat, Cookie=phone_cookie).status_code == 202
            retry = submit(phone, chat, Cookie=phone_cookie).json()
            done = terminal(phone, retry["turn_id"], Cookie=phone_cookie)
            assert done["status"] == "completed"
            assert submit(phone, chat, Cookie=phone_cookie).json() == done

        history_path = f"/api/conversations/{chat}/history"

        def history_with(count):
            rows = web.get(history_path).json()["messages"]
            return rows if len(rows) == count else None

        spoken, answer = until(lambda: history_with(2))
        assert spoken["message_id"] == done["message_id"]
        assert (spoken["source"], spoken["role"], spoken["text"]) == ("voice", "user", nickname_request)
        assert (answer["source"], answer["role"], answer["reply_to_message_id"]) == (
            "voice", "assistant", spoken["message_id"],
        )
        [memory] = web.get("/api/memories").json()
        assert memory["source_message_id"] == spoken["message_id"]
        assert web.get(f"/api/memories/{memory['id']}/source").json()["source"] == "voice"
        assert web.post("/api/messages", json=message(chat, text=next_question)).status_code == 202
        assert until(lambda: history_with(4))[-1]["text"] == "星禾，你好。"


@pytest.mark.parametrize(
    ("limits", "failure"),
    [({"messages_per_minute": 1}, "rate_limited"), ({"max_user_messages": 1}, "conversation_limit")],
)
def test_voice_and_text_share_message_limits(harness, limits, failure):
    with harness(transcribe=lambda _: "以后叫我星禾。", **limits) as (_, client, database):
        chat = conversation(client)
        assert client.post("/api/messages", json=message(chat)).status_code == 202
        pending = submit(client, chat).json()
        failed = terminal(client, pending["turn_id"])
        assert (failed["status"], failed["failure_code"], failed["message_id"]) == ("failed", failure, None)
        assert submit(client, chat).json() == failed
        assert client.get("/api/memories").json() == []
        with connect(database) as conn:
            assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_device_revoked_after_transcribing_cannot_write_voice_message(harness, monkeypatch):
    processing = Event()
    resume = Event()
    original = voice.complete_turn

    def complete(*args, **kwargs):
        processing.set()
        assert resume.wait(10)
        original(*args, **kwargs)

    monkeypatch.setattr(voice, "complete_turn", complete)
    with harness(transcribe=lambda _: "以后叫我星禾。") as (app, client, database):
        chat = conversation(client)
        device, cookie = pair(client)
        try:
            with closing(TestClient(app)) as peer:
                turn_id = submit(peer, chat, Cookie=cookie).json()["turn_id"]
                assert processing.wait(5)
                assert peer.get(f"{URL}/{turn_id}", headers={"Cookie": cookie}).json()["status"] == "processing_text"
                assert client.delete(f"/api/devices/{device}").status_code == 204
                assert peer.get(f"{URL}/{turn_id}", headers={"Cookie": cookie}).status_code == 401
        finally:
            resume.set()

        def rejected():
            with connect(database) as conn:
                row = conn.execute("SELECT failure_code FROM voice_turns WHERE id=?", (turn_id,)).fetchone()
                return row["failure_code"]

        assert until(rejected) == "device_revoked"
        assert client.get(f"/api/conversations/{chat}/history").json()["messages"] == []
        assert client.get("/api/memories").json() == []


def test_voice_finalize_rolls_back_message_memory_job_and_event_on_failure(harness):
    with harness(transcribe=lambda _: "以后叫我星禾。") as (_, client, database):
        chat = conversation(client)
        with connect(database, write=True) as conn:
            conn.execute(
                """CREATE TRIGGER fail_voice_finalize BEFORE UPDATE OF status ON voice_turns
                   WHEN NEW.status='completed'
                   BEGIN SELECT RAISE(ABORT, 'injected test failure'); END"""
            )
        turn_id = submit(client, chat).json()["turn_id"]
        assert terminal(client, turn_id)["failure_code"] == "rerecord_required"
        with connect(database) as conn:
            for table in ("messages", "memories", "jobs"):
                assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
            assert conn.execute("SELECT COUNT(*) FROM events WHERE kind='message.created'").fetchone()[0] == 0
