from time import sleep

from server import sherpa_asr
from server.voice import MAX_FRAMES
from conftest import conversation, message
from test_voice import submit, terminal, turn_status, until, wav


def stalled_recognizer(connection, audio, model_dir, threads):
    with connection:
        connection.send(("ready", ""))
        while True:
            try:
                connection.recv()
            except EOFError:
                return
            if bytes(audio[:2]) == b"\x01\x00":
                sleep(30)
            connection.send(("result", "本地转写已恢复。"))


def test_sherpa_timeout_ends_process_and_keeps_text_available(harness, monkeypatch, tmp_path):
    (tmp_path / "model.int8.onnx").touch()
    (tmp_path / "tokens.txt").touch()
    monkeypatch.setattr(sherpa_asr, "recognize_in_process", stalled_recognizer)
    asr = sherpa_asr.SherpaTranscriber(tmp_path, max_pcm_bytes=MAX_FRAMES * 2, timeout_seconds=3)
    asr.start()
    try:
        previous_process = asr.process
        with harness(transcribe=asr) as (_, client, _):
            chat = conversation(client)
            first = submit(client, chat).json()["turn_id"]
            until(lambda: turn_status(client, first)["status"] == "transcribing")
            text = client.post("/api/messages", json=message(chat)).json()["message_id"]

            def text_replied():
                history = client.get(f"/api/conversations/{chat}/history").json()["messages"]
                return any(row["reply_to_message_id"] == text for row in history)

            until(text_replied)
            assert turn_status(client, first)["status"] == "transcribing"
            failed = terminal(client, first)
            assert failed["failure_code"] == "transcription_timeout"
            assert failed["message_id"] is None
            assert asr.process is None
            following = submit(client, chat, "after-timeout", wav(b"\x02\x00")).json()["turn_id"]
            success = terminal(client, following)
            assert success["transcript"] == "本地转写已恢复。"
            assert success["message_id"] is not None
            assert asr.process is not previous_process
            assert not any(asr.audio)
    finally:
        asr.close()
