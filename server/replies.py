import asyncio
import json
import logging
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter, time

from .database import connect
from .synthesis import queue_synthesis

LEASE_SECONDS = 10
POLL_SECONDS = 0.5
FIXED_REPLY = "我收到你的消息了。"
CONTEXT_TOO_LONG = "context_too_long"
SHORTEN_INPUT = "这条消息超出上下文预算，请缩短后重新发送。"
logger = logging.getLogger("uvicorn.error")


@dataclass(frozen=True)
class ReplyInput:
    database: Path
    conversation_id: int
    message_id: int
    text: str
    job_id: int | None = None


class ContextTooLong(ValueError):
    def __init__(self) -> None:
        super().__init__(SHORTEN_INPUT)


def fixed_reply(_: ReplyInput) -> str:
    return FIXED_REPLY


def record_event(conn: sqlite3.Connection, job: sqlite3.Row, kind: str, payload: dict) -> None:
    conn.execute(
        "INSERT INTO events (user_id, conversation_id, kind, payload) VALUES (?, ?, ?, ?)",
        (job["user_id"], job["conversation_id"], kind, json.dumps(payload, ensure_ascii=False)),
    )


def claim(
    database: Path, lease_seconds: int = LEASE_SECONDS, on_event: Callable[[], None] | None = None,
) -> sqlite3.Row | None:
    with connect(database, write=True) as conn:
        job = conn.execute(
            """SELECT j.id, j.attempts + 1 AS attempt, j.message_id, m.conversation_id,
                      m.device_id, m.body, m.source, m.created_at, c.user_id, j.status AS previous_status
               FROM jobs j JOIN messages m ON m.id = j.message_id
               JOIN conversations c ON c.id = m.conversation_id
               WHERE (j.status = 'pending' OR
                      (j.status = 'running' AND j.lease_expires_at <= unixepoch()))
                 AND NOT EXISTS (
                     SELECT 1 FROM jobs earlier JOIN messages previous ON previous.id = earlier.message_id
                     WHERE previous.conversation_id = m.conversation_id AND previous.sequence < m.sequence
                       AND earlier.status IN ('pending', 'running')
                 )
                 AND NOT EXISTS (
                     SELECT 1 FROM jobs active JOIN messages current ON current.id = active.message_id
                     WHERE current.conversation_id = m.conversation_id
                       AND active.status = 'running' AND active.lease_expires_at > unixepoch()
                 )
               ORDER BY j.id LIMIT 1"""
        ).fetchone()
        if job is None:
            return None
        conn.execute(
            """UPDATE jobs SET status = 'running', attempts = ?, lease_expires_at = unixepoch() + ?
               WHERE id = ?""",
            (job["attempt"], lease_seconds, job["id"]),
        )
        conn.execute("UPDATE messages SET status = 'running' WHERE id = ?", (job["message_id"],))
        record_event(conn, job, "reply.started", {"message_id": job["message_id"]})
    logger.info(
        "job message_id=%s source=%s attempt=%s status=running reclaimed=%s",
        job["message_id"], job["source"], job["attempt"], job["previous_status"] == "running",
    )
    if on_event is not None:
        on_event()
    return job


def finish(
    database: Path, job: sqlite3.Row, reply: str | None, on_event: Callable[[], None] | None = None,
    *, model_ms: float | None = None, failure_code: str | None = None, enable_synthesis: bool = False,
) -> None:
    status = "failed" if reply is None else "completed"
    with connect(database, write=True, on_commit=on_event) as conn:
        current = conn.execute(
            "SELECT attempts, status, lease_expires_at <= unixepoch() AS expired FROM jobs WHERE id = ?",
            (job["id"],),
        ).fetchone()
        if current is None or current["attempts"] != job["attempt"] or current["status"] != "running":
            logger.info("job message_id=%s source=%s attempt=%s status=stale_completion model_ms=%s",
                        job["message_id"], job["source"], job["attempt"], model_ms)
            return
        conn.execute(
            """UPDATE jobs SET status = ?, lease_expires_at = NULL
               WHERE id = ?""",
            (status, job["id"]),
        )
        conn.execute("UPDATE messages SET status = ?, failure_code = ? WHERE id = ?",
                     (status, failure_code, job["message_id"]))
        if reply is None:
            payload = {"message_id": job["message_id"]}
            if failure_code:
                payload["failure_code"] = failure_code
            record_event(conn, job, "reply.failed", payload)
        delivery_text = reply
        if failure_code == CONTEXT_TOO_LONG and job["source"] == "qq":
            delivery_text = SHORTEN_INPUT
        if delivery_text is not None:
            reply_id = conn.execute(
                """INSERT INTO messages
                   (conversation_id, device_id, sequence, client_message_id, body, status, role,
                    reply_to_message_id, source)
                   SELECT ?, ?, COALESCE(MAX(sequence), 0) + 1, ?, ?, 'completed', 'assistant', ?, ?
                   FROM messages WHERE conversation_id = ?
                   RETURNING id""",
                (job["conversation_id"], job["device_id"], uuid.uuid4().hex,
                 delivery_text, job["message_id"], job["source"], job["conversation_id"]),
            ).fetchone()["id"]
            if reply is not None:
                record_event(conn, job, "reply.completed", {"message_id": job["message_id"], "reply_id": reply_id})
                if enable_synthesis and job["source"] == "voice":
                    queue_synthesis(conn, reply_id, job["message_id"])
            conn.execute(
                """INSERT INTO deliveries(channel_event_id, message_id)
                   SELECT id, ? FROM channel_events WHERE message_id = ?""",
                (reply_id, job["message_id"]),
            )
    logger.info(
        "job message_id=%s source=%s attempt=%s status=%s late=%s model_ms=%s age_seconds=%s",
        job["message_id"], job["source"], job["attempt"], status, bool(current["expired"]), model_ms,
        max(0, int(time()) - job["created_at"]),
    )


def process_next(
    database: Path, generate: Callable[[ReplyInput], str], lease_seconds: int,
    on_event: Callable[[], None] | None = None, *, enable_synthesis: bool = False,
) -> bool:
    job = claim(database, lease_seconds, on_event)
    if job is None:
        return False
    started = perf_counter()
    failure_code = None
    try:
        reply = generate(ReplyInput(database, job["conversation_id"], job["message_id"], job["body"], job["id"]))
    except ContextTooLong:
        reply = None
        failure_code = CONTEXT_TOO_LONG
    except Exception:
        reply = None
    finish(database, job, reply, on_event, model_ms=round((perf_counter() - started) * 1000, 1),
           failure_code=failure_code, enable_synthesis=enable_synthesis)
    return True


async def run_worker(
    database: Path, generate: Callable[[ReplyInput], str], stop: asyncio.Event, lease_seconds: int,
    on_event: Callable[[], None], *, enable_synthesis: bool = False,
) -> None:
    while not stop.is_set():
        try:
            if await asyncio.to_thread(
                process_next, database, generate, lease_seconds, on_event, enable_synthesis=enable_synthesis,
            ):
                continue
        except sqlite3.Error:
            logger.exception("Reply worker database operation failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            pass
