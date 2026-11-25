import asyncio
import hashlib
import logging
import sqlite3
import wave
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from time import perf_counter
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request

from .database import connect
from .messages import Device, check_message_limits, queue_message, require_conversation
from .rate_limit import MessageRateLimit

router = APIRouter(prefix="/api/voice")
logger = logging.getLogger("uvicorn.error")
Transcriber = Callable[[bytes], str]
MAX_WAV_BYTES = 1024 * 1024
MAX_FRAMES = 30 * 16000
QUEUE_CAPACITY = 8
TURN_FIELDS = """id AS turn_id, recording_id, conversation_id, status,
                 transcript, message_id, failure_code, transcription_ms, created_at, updated_at"""


def fixed_transcript(_: bytes) -> str:
    return "固定转写验证。"


def recover_voice_turns(database: Path, turn_id: int | None = None) -> None:
    with connect(database, write=True) as conn:
        conn.execute(
            """UPDATE voice_turns SET status='failed', failure_code='rerecord_required',
                   transcript=NULL, updated_at=unixepoch()
               WHERE status IN ('pending','transcribing','processing_text')
                 AND (? IS NULL OR id=?)""",
            (turn_id, turn_id),
        )


def decode_wav(data: bytes | bytearray) -> bytes:
    try:
        with wave.open(BytesIO(data), "rb") as audio:
            if (audio.getnchannels(), audio.getframerate(), audio.getsampwidth()) != (1, 16000, 2):
                raise HTTPException(415, "录音须为单声道 16 kHz、16 位 PCM WAV")
            frames = audio.getnframes()
            if frames > MAX_FRAMES:
                raise HTTPException(413, "录音时长不能超过 30 秒")
            pcm = audio.readframes(frames + 1)
            if len(pcm) != frames * 2:
                raise HTTPException(415, "WAV 录音数据不完整")
            return pcm
    except (wave.Error, EOFError) as error:
        raise HTTPException(415, "无法读取 PCM WAV 录音") from error


def register_turn(database, device, conversation_id, recording_id, digest, *, queue_full):
    with connect(database, write=True) as conn:
        if not conn.execute(
            "SELECT 1 FROM devices WHERE id=? AND revoked_at IS NULL", (device["id"],),
        ).fetchone():
            raise HTTPException(401, "请先配对设备")
        require_conversation(conn, conversation_id, device)
        existing = conn.execute(
            f"SELECT {TURN_FIELDS}, audio_sha256 FROM voice_turns WHERE device_id=? AND recording_id=?",
            (device["id"], recording_id),
        ).fetchone()
        if existing is not None:
            if existing["conversation_id"] != conversation_id or existing["audio_sha256"] != digest:
                raise HTTPException(409, "同一录音 ID 不能提交不同内容或会话")
            result = dict(existing)
            del result["audio_sha256"]
            return result, False
        if queue_full:
            raise HTTPException(503, "转写队列已满，请稍后用同一录音 ID 重试",
                                headers={"Retry-After": "1"})
        row = conn.execute(
            f"""INSERT INTO voice_turns(device_id, conversation_id, recording_id, audio_sha256)
                VALUES (?,?,?,?) RETURNING {TURN_FIELDS}""",
            (device["id"], conversation_id, recording_id, digest),
        ).fetchone()
        return dict(row), True


def advance_turn(database, turn_id, expected, status, *, failure_code=None, elapsed=None):
    with connect(database, write=True) as conn:
        row = conn.execute(
            """SELECT d.revoked_at FROM voice_turns v JOIN devices d ON d.id=v.device_id
               WHERE v.id=? AND v.status=?""", (turn_id, expected),
        ).fetchone()
        if row is None:
            return False
        if row["revoked_at"] is not None:
            status, failure_code = "failed", "device_revoked"
        conn.execute(
            """UPDATE voice_turns SET status=?, failure_code=?,
                   transcription_ms=COALESCE(?, transcription_ms), updated_at=unixepoch() WHERE id=?""",
            (status, failure_code, elapsed, turn_id),
        )
    logger.info("voice turn_id=%s status=%s failure_code=%s", turn_id, status, failure_code)
    return status != "failed"


def complete_turn(
    database: Path, turn_id: int, transcript: str, max_user_messages: int,
    message_rate: MessageRateLimit, wake: Callable[[], None],
) -> None:
    with connect(database, write=True, on_commit=wake) as conn:
        turn = conn.execute(
            """SELECT v.device_id, v.conversation_id, d.user_id, d.revoked_at, c.user_id AS owner_id
               FROM voice_turns v JOIN devices d ON d.id=v.device_id
               JOIN conversations c ON c.id=v.conversation_id
               WHERE v.id=? AND v.status='processing_text' AND v.message_id IS NULL""",
            (turn_id,),
        ).fetchone()
        if turn is None:
            return
        failure = None
        if turn["revoked_at"] is not None:
            failure = "device_revoked"
        elif turn["user_id"] != turn["owner_id"]:
            failure = "conversation_forbidden"
        else:
            try:
                check_message_limits(conn, turn["conversation_id"], turn["device_id"],
                                     max_user_messages, message_rate)
            except HTTPException as exc:
                failure = "rate_limited" if exc.status_code == 429 else "conversation_limit"
        if failure is not None:
            conn.execute(
                "UPDATE voice_turns SET status='failed', failure_code=?, updated_at=unixepoch() WHERE id=?",
                (failure, turn_id),
            )
        else:
            message = queue_message(
                conn, user_id=turn["user_id"], conversation_id=turn["conversation_id"],
                device_id=turn["device_id"], client_id=f"voice:{uuid4().hex}", text=transcript, source="voice",
            )
            conn.execute(
                """UPDATE voice_turns SET status='completed', transcript=?, message_id=?,
                   updated_at=unixepoch() WHERE id=?""",
                (transcript, message["id"], turn_id),
            )
    if failure is not None:
        logger.info("voice turn_id=%s status=failed failure_code=%s", turn_id, failure)
    else:
        logger.info("voice turn_id=%s status=completed message_id=%s", turn_id, message["id"])


def process_turn(
    database: Path, turn_id: int, pcm: bytes, transcribe: Transcriber,
    max_user_messages: int, message_rate: MessageRateLimit, wake: Callable[[], None],
) -> None:
    if not advance_turn(database, turn_id, "pending", "transcribing"):
        return
    started = perf_counter()
    if not any(pcm):
        advance_turn(database, turn_id, "transcribing", "failed", failure_code="empty_audio")
        return
    try:
        raw = transcribe(pcm)
    except Exception as error:
        logger.warning("voice turn_id=%s transcriber_error_type=%s", turn_id, type(error).__name__)
        code = "transcription_timeout" if isinstance(error, TimeoutError) else "transcription_failed"
        advance_turn(database, turn_id, "transcribing", "failed", failure_code=code,
                     elapsed=(perf_counter() - started) * 1000)
        return
    if not advance_turn(database, turn_id, "transcribing", "processing_text",
                        elapsed=(perf_counter() - started) * 1000):
        return
    transcript = raw.strip() if isinstance(raw, str) else ""
    has_words = any(character.isalnum() for character in transcript)
    if not has_words or len(transcript) > 8000:
        code = "invalid_transcript" if has_words else "empty_transcript"
        advance_turn(database, turn_id, "processing_text", "failed", failure_code=code)
        return
    complete_turn(database, turn_id, transcript, max_user_messages, message_rate, wake)


async def run_voice_worker(
    database: Path, queue: asyncio.Queue, transcribe: Transcriber, stop: asyncio.Event,
    max_user_messages: int, message_rate: MessageRateLimit, wake: Callable[[], None],
) -> None:
    while not stop.is_set():
        try:
            turn_id, pcm = await asyncio.wait_for(queue.get(), timeout=0.5)
        except TimeoutError:
            continue
        try:
            await asyncio.to_thread(
                process_turn, database, turn_id, pcm, transcribe, max_user_messages, message_rate, wake,
            )
        except sqlite3.Error:
            logger.exception("voice turn_id=%s database operation failed", turn_id)
            try:
                await asyncio.to_thread(recover_voice_turns, database, turn_id)
            except sqlite3.Error:
                logger.exception("voice turn_id=%s could not record failure", turn_id)
        finally:
            del pcm
            queue.task_done()


@router.post("/transcriptions", status_code=202)
async def submit_voice(
    request: Request, device: Device, conversation_id: Annotated[int, Query(gt=0)],
    recording_id: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict:
    queue = request.app.state.voice_queue
    if queue is None:
        raise HTTPException(503, "语音转写尚未启用")
    database = request.app.state.database
    with connect(database) as conn:
        require_conversation(conn, conversation_id, device)
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "audio/wav":
        raise HTTPException(415, "请使用 audio/wav 上传录音")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_WAV_BYTES:
            raise HTTPException(413, "录音体积超过 1 MiB")
        body.extend(chunk)
    pcm = decode_wav(body)
    digest = hashlib.sha256(body).hexdigest()
    async def accept() -> dict:
        async with request.app.state.voice_submit_lock:
            result, created = await asyncio.to_thread(
                register_turn, database, device, conversation_id, recording_id, digest, queue_full=queue.full(),
            )
            if created:
                queue.put_nowait((result["turn_id"], pcm))
            return result

    # Finish enqueueing even if the submitting client disconnects after validation.
    return await asyncio.shield(accept())


@router.get("/transcriptions/{turn_id}")
def voice_status(turn_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database) as conn:
        row = conn.execute(
            f"SELECT {TURN_FIELDS} FROM voice_turns WHERE id=? AND device_id=?",
            (turn_id, device["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "语音任务不存在")
        require_conversation(conn, row["conversation_id"], device)
    return dict(row)
