import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints, model_validator

from .database import connect
from .diary_store import clean_text
from .memories import Admin
from .messages import conversation_for_user
from .role_state import ClockText, clock_text, in_rest_hours, local_datetime, minute_value

router = APIRouter(prefix="/api/proactive")
logger = logging.getLogger("uvicorn.error")
IDLE_SECONDS = 20 * 60
SLOT_SECONDS = 15 * 60
MAX_MESSAGE = 300
Presence = Callable[[int, int], bool]


class ProactiveSettings(BaseModel):
    enabled: bool
    quiet_start: ClockText | None
    quiet_end: ClockText | None
    daily_limit: Annotated[int, Field(ge=1, le=12)]
    cooldown_minutes: Annotated[int, Field(ge=15, le=1440)]
    target_device_id: Annotated[int, Field(gt=0)] | None

    @model_validator(mode="after")
    def validate_settings(self):
        if ((self.quiet_start is None) != (self.quiet_end is None)
                or self.quiet_start is not None and self.quiet_start == self.quiet_end):
            raise ValueError("静默开始与结束须一同留空或设为不同时间")
        if self.enabled and self.target_device_id is None:
            raise ValueError("启用前请选择目标终端")
        return self


class NoteBody(BaseModel):
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    due_in_minutes: Annotated[int, Field(ge=0, le=10080)]


@dataclass(frozen=True)
class Topic:
    kind: str
    id: int
    body: str


@dataclass(frozen=True)
class Trigger:
    id: int
    user_id: int
    conversation_id: int
    target_device_id: int
    revision: int
    latest_user_id: int | None
    nickname: str
    topic: Topic


ProactiveGenerator = Callable[[Trigger], str | None]


def user_settings(conn: sqlite3.Connection, user_id: int) -> dict:
    row = conn.execute("SELECT * FROM proactive_settings WHERE user_id=?", (user_id,)).fetchone()
    if row is None:
        return {"enabled": False, "quiet_start": "22:00", "quiet_end": "08:00",
                "daily_limit": 2, "cooldown_minutes": 120, "target_device_id": None}
    return {
        "enabled": bool(row["enabled"]), "quiet_start": clock_text(row["quiet_start"]),
        "quiet_end": clock_text(row["quiet_end"]), "daily_limit": row["daily_limit"],
        "cooldown_minutes": row["cooldown_minutes"], "target_device_id": row["target_device_id"],
    }


def eligibility(conn: sqlite3.Connection, user_id: int, now: datetime,
                online: Presence) -> tuple[sqlite3.Row, int | None] | None:
    state = conn.execute(
        """SELECT s.*, u.timezone, c.id AS conversation_id
           FROM proactive_settings s JOIN users u ON u.id=s.user_id
           JOIN devices d ON d.id=s.target_device_id AND d.user_id=u.id AND d.revoked_at IS NULL
           JOIN conversations c ON c.user_id=u.id WHERE s.enabled=1 AND u.id=?""", (user_id,),
    ).fetchone()
    if state is None or not online(user_id, state["target_device_id"]):
        return None
    local = local_datetime(state["timezone"], now)
    if in_rest_hours(local.hour * 60 + local.minute, state["quiet_start"], state["quiet_end"]):
        return None
    latest = conn.execute(
        """SELECT id, created_at FROM messages WHERE conversation_id=? AND role='user'
           ORDER BY sequence DESC LIMIT 1""", (state["conversation_id"],),
    ).fetchone()
    stamp = int(now.timestamp())
    if latest is not None and stamp - latest["created_at"] < IDLE_SECONDS:
        return None
    if conn.execute("SELECT 1 FROM jobs WHERE status IN ('pending','running') LIMIT 1").fetchone():
        return None
    start = int(datetime.combine(local.date(), time.min, local.tzinfo).timestamp())
    end = int(datetime.combine(local.date() + timedelta(days=1), time.min, local.tzinfo).timestamp())
    count, last = conn.execute(
        """SELECT COUNT(CASE WHEN published_at>=? AND published_at<? THEN 1 END), MAX(published_at)
           FROM proactive_runs WHERE user_id=? AND status='published'""", (start, end, user_id),
    ).fetchone()
    if count >= state["daily_limit"] or last is not None and stamp - last < state["cooldown_minutes"] * 60:
        return None
    return state, latest["id"] if latest else None


def select_topic(conn: sqlite3.Connection, user_id: int, stamp: int) -> Topic | None:
    # A note has priority over one of the user's confirmed shared experiences.
    row = conn.execute(
        """SELECT id, body FROM proactive_notes WHERE user_id=? AND due_at<=? AND resolved_at IS NULL
           ORDER BY due_at, id LIMIT 1""", (user_id, stamp),
    ).fetchone()
    if row:
        return Topic("note", row["id"], row["body"])
    row = conn.execute(
        """SELECT id, body FROM memories WHERE user_id=? AND status='active' AND kind IN ('agreement','memory')
           ORDER BY updated_at DESC, id DESC LIMIT 1""", (user_id,),
    ).fetchone()
    return Topic("memory", row["id"], row["body"]) if row else None


def claim_trigger(conn: sqlite3.Connection, now: datetime, online: Presence) -> Trigger | None:
    stamp = int(now.timestamp())
    slot = stamp // SLOT_SECONDS
    users = conn.execute(
        """SELECT user_id FROM proactive_settings WHERE enabled=1
           AND NOT EXISTS (SELECT 1 FROM proactive_runs r WHERE r.user_id=proactive_settings.user_id AND r.slot=?)
           ORDER BY user_id""", (slot,),
    ).fetchall()
    for (user_id,) in users:
        current = eligibility(conn, user_id, now, online)
        if current is None or (topic := select_topic(conn, user_id, stamp)) is None:
            continue
        row, latest = current
        nickname = conn.execute(
            "SELECT body FROM memories WHERE user_id=? AND status='active' AND kind='nickname'", (user_id,),
        ).fetchone()
        run_id = conn.execute("INSERT INTO proactive_runs(user_id, slot, status) VALUES (?, ?, 'running')",
                              (user_id, slot)).lastrowid
        return Trigger(run_id, user_id, row["conversation_id"], row["target_device_id"], row["revision"],
                       latest, nickname["body"] if nickname else "", topic)
    return None


def finish_trigger(
    conn: sqlite3.Connection, trigger: Trigger, text: str | None, now: datetime, online: Presence, *,
    failed: bool = False,
) -> bool:
    row = conn.execute("SELECT user_id FROM proactive_runs WHERE id=? AND status='running'",
                       (trigger.id,)).fetchone()
    if row is None or row["user_id"] != trigger.user_id:
        return False
    if not text:
        conn.execute("UPDATE proactive_runs SET status=? WHERE id=?",
                     ("failed" if failed else "silent", trigger.id))
        return False
    stamp = int(now.timestamp())
    current = eligibility(conn, trigger.user_id, now, online)
    if (current is None or current[1] != trigger.latest_user_id
            or current[0]["revision"] != trigger.revision
            or current[0]["target_device_id"] != trigger.target_device_id
            or select_topic(conn, trigger.user_id, stamp) != trigger.topic):
        conn.execute("UPDATE proactive_runs SET status='blocked' WHERE id=?", (trigger.id,))
        return False
    body = clean_text(text, MAX_MESSAGE)
    if not body:
        conn.execute("UPDATE proactive_runs SET status='silent' WHERE id=?", (trigger.id,))
        return False
    message = conn.execute(
        """INSERT INTO messages(conversation_id, sequence, client_message_id, body, status, role, source, created_at)
           SELECT ?, COALESCE(MAX(sequence),0)+1, ?, ?, 'completed', 'assistant', 'proactive', ?
           FROM messages WHERE conversation_id=? RETURNING id, sequence, created_at""",
        (trigger.conversation_id, f"proactive:{trigger.id}", body, stamp, trigger.conversation_id),
    ).fetchone()
    payload = {"message_id": message["id"], "sequence": message["sequence"], "created_at": message["created_at"],
               "text": body, "role": "assistant", "status": "completed", "source": "proactive"}
    conn.execute(
        """INSERT INTO events(user_id, conversation_id, kind, payload, target_device_id)
           VALUES (?, ?, 'message.created', ?, ?)""",
        (trigger.user_id, trigger.conversation_id, json.dumps(payload, ensure_ascii=False), trigger.target_device_id),
    )
    if trigger.topic.kind == "note":
        conn.execute("UPDATE proactive_notes SET resolved_at=? WHERE id=?", (stamp, trigger.topic.id))
    conn.execute("UPDATE proactive_runs SET status='published', published_at=? WHERE id=?", (stamp, trigger.id))
    return True


def process_proactive(
    database: Path, generate: ProactiveGenerator, online: Presence, wake: Callable[[], None],
    *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> bool:
    with connect(database, write=True) as conn:
        trigger = claim_trigger(conn, clock(), online)
    if trigger is None:
        return False
    failed = False
    try:
        text = generate(trigger)
    except Exception as exc:
        failed, text = True, None
        logger.warning("proactive_generation_failed run_id=%s error_type=%s", trigger.id, type(exc).__name__)
    for attempt in range(2):
        try:
            with connect(database, write=True, on_commit=wake) as conn:
                finish_trigger(conn, trigger, text, clock(), online, failed=failed)
            break
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 0xff
            if attempt or code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            logger.warning("proactive_publication_retry run_id=%s", trigger.id)
    return True


@router.get("/settings")
def read_settings(request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database) as conn:
        return user_settings(conn, admin["user_id"])


@router.put("/settings")
def save_settings(body: ProactiveSettings, request: Request, admin: Admin) -> dict:
    user_id = admin["user_id"]
    with connect(request.app.state.database, write=True) as conn:
        if body.target_device_id is not None and not conn.execute(
            "SELECT 1 FROM devices WHERE id=? AND user_id=? AND revoked_at IS NULL", (body.target_device_id, user_id),
        ).fetchone():
            raise HTTPException(404, "目标终端不存在或已撤销")
        conn.execute(
            """INSERT INTO proactive_settings
                   (user_id, enabled, quiet_start, quiet_end, daily_limit, cooldown_minutes, target_device_id, revision)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1)
               ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled, quiet_start=excluded.quiet_start,
               quiet_end=excluded.quiet_end, daily_limit=excluded.daily_limit, cooldown_minutes=excluded.cooldown_minutes,
               target_device_id=excluded.target_device_id, revision=proactive_settings.revision+1""",
            (user_id, body.enabled, minute_value(body.quiet_start) if body.quiet_start else None,
             minute_value(body.quiet_end) if body.quiet_end else None,
             body.daily_limit, body.cooldown_minutes, body.target_device_id),
        )
        conversation_for_user(conn, user_id)
        return user_settings(conn, user_id)


@router.get("/notes")
def read_notes(request: Request, admin: Admin) -> list[dict]:
    with connect(request.app.state.database) as conn:
        return [dict(row) for row in conn.execute(
            """SELECT id, body, due_at FROM proactive_notes WHERE user_id=? AND resolved_at IS NULL
               ORDER BY due_at, id""", (admin["user_id"],),
        )]


@router.post("/notes", status_code=201)
def create_note(body: NoteBody, request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database, write=True) as conn:
        row = conn.execute(
            """INSERT INTO proactive_notes(user_id, body, due_at) VALUES (?, ?, unixepoch()+?)
               RETURNING id, body, due_at""", (admin["user_id"], body.body, body.due_in_minutes * 60),
        ).fetchone()
        return dict(row)


@router.delete("/notes/{note_id}", status_code=204)
def remove_note(note_id: int, request: Request, admin: Admin) -> Response:
    with connect(request.app.state.database, write=True) as conn:
        if not conn.execute(
            "DELETE FROM proactive_notes WHERE id=? AND user_id=? AND resolved_at IS NULL",
            (note_id, admin["user_id"]),
        ).rowcount:
            raise HTTPException(404, "便条不存在或已处理")
    return Response(status_code=204)
