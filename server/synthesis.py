import asyncio
import json
import logging
import sqlite3
import struct
import wave
from collections.abc import Awaitable, Callable
from io import BytesIO
from math import pi, sin
from pathlib import Path
from time import perf_counter
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from .database import connect
from .devices import require_device

router = APIRouter(prefix="/api/voice/transcriptions")
Device = Annotated[sqlite3.Row, Depends(require_device)]
Synthesizer = Callable[[str], Awaitable[bytes]]
logger = logging.getLogger("uvicorn.error")
DEFAULT_TIMEOUT_SECONDS = 10
MAX_AUDIO_BYTES = 2 * 1024 * 1024
AUDIO_TTL_SECONDS = 3600
SAMPLE_RATE = 24000
STATUS_FIELDS = """s.id AS synthesis_id, s.voice_turn_id, s.assistant_message_id,
                  CASE WHEN s.expires_at <= unixepoch() THEN 'expired' ELSE s.status END AS status,
                  s.attempts, CASE WHEN s.expires_at <= unixepoch() THEN NULL ELSE s.failure_code END AS failure_code,
                  s.synthesis_ms, s.updated_at, s.expires_at"""
AUDIO_HEADERS = {"Cache-Control": "private, no-store"}


def audio_path(turn_id: int) -> str:
    return f"/api/voice/transcriptions/{turn_id}/synthesis/audio"


async def fixed_synthesis(_: str) -> bytes:
    """A short test tone for exercising the WAV contract."""
    frames = SAMPLE_RATE // 5
    pcm = struct.pack(f"<{frames}h", *(round(3600 * sin(2 * pi * 440 * i / SAMPLE_RATE)) for i in range(frames)))
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue()


def queue_synthesis(conn: sqlite3.Connection, assistant_id: int, user_message_id: int) -> None:
    conn.execute(
        """INSERT INTO synthesis_jobs(voice_turn_id, assistant_message_id)
           SELECT v.id, ? FROM voice_turns v JOIN devices d ON d.id=v.device_id
           WHERE v.message_id=? AND v.status='completed' AND d.revoked_at IS NULL
           ON CONFLICT(voice_turn_id) DO NOTHING""",
        (assistant_id, user_message_id),
    )


def recover_synthesis(database: Path) -> None:
    with connect(database, write=True) as conn:
        conn.execute(
            """UPDATE synthesis_jobs SET status='failed', failure_code='synthesis_interrupted', updated_at=unixepoch()
               WHERE status='running'"""
        )


def claim_synthesis(database: Path) -> sqlite3.Row | None:
    with connect(database, write=True) as conn:
        return conn.execute(
            """UPDATE synthesis_jobs SET status='running', attempts=attempts+1, updated_at=unixepoch()
               WHERE id=(SELECT MIN(id) FROM synthesis_jobs WHERE status='pending')
               RETURNING id, attempts,
                 (SELECT body FROM messages WHERE id=assistant_message_id) AS body,
                 (SELECT d.revoked_at FROM voice_turns v JOIN devices d ON d.id=v.device_id
                  WHERE v.id=voice_turn_id) AS revoked_at"""
        ).fetchone()


def finish_synthesis(
    database: Path, job: sqlite3.Row, audio: bytes | None, failure: str | None, elapsed: float,
    on_event: Callable[[], None],
) -> None:
    with connect(database, write=True) as conn:
        target = conn.execute(
            """SELECT d.revoked_at, d.user_id, v.device_id, v.conversation_id
               FROM synthesis_jobs s JOIN voice_turns v ON v.id=s.voice_turn_id
               JOIN devices d ON d.id=v.device_id WHERE s.id=?""",
            (job["id"],),
        ).fetchone()
        if target is None:
            return
        if target["revoked_at"] is not None:
            audio, failure = None, "device_revoked"
        status = "ready" if failure is None else "failed"
        result = conn.execute(
            """UPDATE synthesis_jobs SET status=?, failure_code=?, audio_wav=?, synthesis_ms=?,
                   updated_at=unixepoch(), expires_at=unixepoch()+?
               WHERE id=? AND status='running' AND attempts=?
               RETURNING id AS synthesis_id, voice_turn_id, assistant_message_id, expires_at""",
            (status, failure, audio, elapsed, AUDIO_TTL_SECONDS if audio is not None else None,
             job["id"], job["attempts"]),
        ).fetchone()
        if result is None:
            return
        if audio is not None:
            payload = {**dict(result), "audio_url": audio_path(result["voice_turn_id"])}
            conn.execute(
                """INSERT INTO events(user_id, conversation_id, kind, payload, target_device_id, expires_at)
                   VALUES (?, ?, 'voice.ready', ?, ?, ?)""",
                (target["user_id"], target["conversation_id"], json.dumps(payload), target["device_id"],
                 result["expires_at"]),
            )
    if audio is not None:
        on_event()
    logger.info("synthesis id=%s attempt=%s status=%s failure_code=%s",
                job["id"], job["attempts"], status, failure)


def valid_wav(audio: bytes) -> bool:
    if (not isinstance(audio, bytes) or not 44 <= len(audio) <= MAX_AUDIO_BYTES
            or struct.unpack_from("<I", audio, 4)[0] + 8 != len(audio)):
        return False
    try:
        with wave.open(BytesIO(audio), "rb") as wav:
            frames = wav.getnframes()
            return (frames > 0 and (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, SAMPLE_RATE)
                    and len(wav.readframes(frames + 1)) == frames * 2)
    except (wave.Error, EOFError):
        return False


async def run_synthesis(
    database: Path, synthesize: Synthesizer, stop: asyncio.Event, timeout: float, on_event: Callable[[], None],
) -> None:
    while not stop.is_set():
        try:
            job = await asyncio.to_thread(claim_synthesis, database)
            if job is not None:
                started = perf_counter()
                audio = None
                failure = None
                if job["revoked_at"] is not None:
                    failure = "device_revoked"
                else:
                    try:
                        candidate = await asyncio.wait_for(synthesize(job["body"]), timeout)
                    except TimeoutError:
                        failure = "synthesis_timeout"
                    except Exception as error:
                        logger.warning("synthesis id=%s provider_error_type=%s", job["id"], type(error).__name__)
                        failure = "synthesis_failed"
                    else:
                        if valid_wav(candidate):
                            audio = candidate
                        else:
                            failure = "invalid_audio"
                await asyncio.to_thread(
                    finish_synthesis, database, job, audio, failure, round((perf_counter() - started) * 1000, 1),
                    on_event,
                )
                continue
        except sqlite3.Error:
            logger.exception("Synthesis worker database operation failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.5)
        except TimeoutError:
            pass


def task_for_device(
    conn: sqlite3.Connection, turn_id: int, device: sqlite3.Row, *, include_audio: bool = False,
) -> sqlite3.Row:
    audio_field = ", CASE WHEN s.expires_at > unixepoch() THEN s.audio_wav END AS audio_wav" if include_audio else ""
    row = conn.execute(
        f"""SELECT {STATUS_FIELDS}{audio_field} FROM synthesis_jobs s JOIN voice_turns v ON v.id=s.voice_turn_id
            JOIN devices d ON d.id=v.device_id JOIN conversations c ON c.id=v.conversation_id
            WHERE v.id=? AND d.id=? AND d.revoked_at IS NULL AND c.user_id=?""",
        (turn_id, device["id"], device["user_id"]),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "语音合成任务不存在", headers=AUDIO_HEADERS)
    return row


def status_payload(row: sqlite3.Row) -> dict:
    return {
        **dict(row),
        "audio_url": audio_path(row["voice_turn_id"]) if row["status"] == "ready" else None,
    }


@router.get("/{turn_id}/synthesis")
def synthesis_status(turn_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database) as conn:
        return status_payload(task_for_device(conn, turn_id, device))


@router.get("/{turn_id}/synthesis/audio", response_class=Response)
def download_synthesis(turn_id: int, request: Request, device: Device) -> Response:
    with connect(request.app.state.database) as conn:
        row = task_for_device(conn, turn_id, device, include_audio=True)
    if row["status"] == "expired":
        raise HTTPException(410, "合成音频已过期", headers=AUDIO_HEADERS)
    if row["status"] != "ready":
        raise HTTPException(409, "合成音频尚未就绪", headers=AUDIO_HEADERS)
    return Response(row["audio_wav"], media_type="audio/wav",
                    headers={**AUDIO_HEADERS, "X-Content-Type-Options": "nosniff"})


@router.post("/{turn_id}/synthesis/retry", status_code=202)
def retry_synthesis(turn_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database, write=True) as conn:
        row = task_for_device(conn, turn_id, device)
        if row["status"] == "failed":
            if not request.app.state.synthesis_enabled:
                raise HTTPException(503, "语音合成尚未启用")
            conn.execute(
                """UPDATE synthesis_jobs SET status='pending', failure_code=NULL, synthesis_ms=NULL,
                       updated_at=unixepoch() WHERE id=?""",
                (row["synthesis_id"],),
            )
            row = task_for_device(conn, turn_id, device)
        return status_payload(row)
