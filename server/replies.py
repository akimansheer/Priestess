import asyncio
import json
import logging
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .database import connect

LEASE_SECONDS = 10
POLL_SECONDS = 0.5
FIXED_REPLY = "我收到你的消息了。"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReplyInput:
    database: Path
    conversation_id: int
    message_id: int
    text: str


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
                      m.device_id, m.body, c.user_id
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
    if on_event is not None:
        on_event()
    return job


def finish(
    database: Path, job: sqlite3.Row, reply: str | None, on_event: Callable[[], None] | None = None,
) -> None:
    status = "failed" if reply is None else "completed"
    with connect(database, write=True, on_commit=on_event) as conn:
        changed = conn.execute(
            """UPDATE jobs SET status = ?, lease_expires_at = NULL
               WHERE id = ? AND attempts = ? AND status = 'running' AND lease_expires_at > unixepoch()""",
            (status, job["id"], job["attempt"]),
        ).rowcount
        if not changed:
            return
        conn.execute("UPDATE messages SET status = ? WHERE id = ?", (status, job["message_id"]))
        if reply is None:
            record_event(conn, job, "reply.failed", {"message_id": job["message_id"]})
            return
        reply_id = conn.execute(
            """INSERT INTO messages
               (conversation_id, device_id, sequence, client_message_id, body, status, role,
                reply_to_message_id, source)
               SELECT ?, ?, COALESCE(MAX(sequence), 0) + 1, ?, ?, 'completed', 'assistant', ?,
                      (SELECT source FROM messages WHERE id = ?)
               FROM messages WHERE conversation_id = ?
               RETURNING id""",
            (job["conversation_id"], job["device_id"], uuid.uuid4().hex,
             reply, job["message_id"], job["message_id"], job["conversation_id"]),
        ).fetchone()["id"]
        record_event(conn, job, "reply.completed", {"message_id": job["message_id"], "reply_id": reply_id})


def process_next(
    database: Path, generate: Callable[[ReplyInput], str], lease_seconds: int,
    on_event: Callable[[], None] | None = None,
) -> bool:
    job = claim(database, lease_seconds, on_event)
    if job is None:
        return False
    try:
        reply = generate(ReplyInput(database, job["conversation_id"], job["message_id"], job["body"]))
    except Exception:
        logger.warning("Reply generation failed for message %s", job["message_id"])
        reply = None
    finish(database, job, reply, on_event)
    return True


async def run_worker(
    database: Path, generate: Callable[[ReplyInput], str], stop: asyncio.Event, lease_seconds: int,
    on_event: Callable[[], None],
) -> None:
    while not stop.is_set():
        try:
            if await asyncio.to_thread(process_next, database, generate, lease_seconds, on_event):
                continue
        except sqlite3.Error:
            logger.exception("Reply worker database operation failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except TimeoutError:
            pass
