import json
import logging
import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints

from .database import connect
from .devices import require_admin, require_device
from .event_store import bounds
from .memories import capture_memory
from .rate_limit import MessageRateLimit
from .replies import CONTEXT_TOO_LONG, SHORTEN_INPUT
from .role_state import RoleSettings, read_role_state, save_role_state

router = APIRouter(prefix="/api")
logger = logging.getLogger("uvicorn.error")
Device = Annotated[sqlite3.Row, Depends(require_device)]
Admin = Annotated[sqlite3.Row, Depends(require_admin)]


class MessageSubmission(BaseModel):
    conversation_id: Annotated[int, Field(gt=0)]
    client_message_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


def conversation_for_user(conn: sqlite3.Connection, user_id: int) -> int:
    conn.execute("INSERT INTO conversations (user_id) VALUES (?) ON CONFLICT(user_id) DO NOTHING", (user_id,))
    return conn.execute("SELECT id FROM conversations WHERE user_id = ?", (user_id,)).fetchone()[0]


def user_message_count(conn: sqlite3.Connection, conversation_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user'", (conversation_id,)
    ).fetchone()[0]


def check_message_limits(
    conn: sqlite3.Connection, conversation_id: int, device_id: int,
    max_user_messages: int, message_rate: MessageRateLimit,
) -> None:
    if user_message_count(conn, conversation_id) >= max_user_messages:
        raise HTTPException(409, "会话消息数已达上限")
    retry_after = message_rate.take(device_id)
    if retry_after is not None:
        raise HTTPException(429, "发送过于频繁，请稍后重试", headers={"Retry-After": str(retry_after)})


def queue_message(
    conn: sqlite3.Connection, *, user_id: int, conversation_id: int, device_id: int | None,
    client_id: str, text: str, source: str, external_id: str | None = None,
) -> sqlite3.Row:
    row = conn.execute(
        """INSERT INTO messages (conversation_id, device_id, sequence, client_message_id, body,
                                 source, external_message_id)
           SELECT ?, ?, COALESCE(MAX(sequence), 0) + 1, ?, ?, ?, ?
           FROM messages WHERE conversation_id = ?
           RETURNING id, sequence, status, created_at""",
        (conversation_id, device_id, client_id, text, source, external_id, conversation_id),
    ).fetchone()
    if source in ("web", "qq", "voice"):
        capture_memory(conn, user_id, row["id"], text)
    conn.execute("INSERT INTO jobs (message_id) VALUES (?)", (row["id"],))
    event = {"message_id": row["id"], "sequence": row["sequence"], "text": text, "role": "user",
             "status": row["status"], "created_at": row["created_at"]}
    conn.execute(
        """INSERT INTO events (user_id, conversation_id, kind, payload)
           VALUES (?, ?, 'message.created', ?)""",
        (user_id, conversation_id, json.dumps(event, ensure_ascii=False)),
    )
    return row


def require_conversation(conn: sqlite3.Connection, conversation_id: int, device: sqlite3.Row) -> None:
    if conn.execute(
        "SELECT 1 FROM conversations WHERE id = ? AND user_id = ?",
        (conversation_id, device["user_id"]),
    ).fetchone() is None:
        raise HTTPException(404, "会话不存在")


@router.post("/conversations/default")
def default_conversation(request: Request, device: Device) -> dict:
    database: Path = request.app.state.database
    with connect(database, write=True) as conn:
        return {"conversation_id": conversation_for_user(conn, device["user_id"])}


@router.get("/role-state")
def get_role_state(request: Request, device: Device) -> dict:
    with connect(request.app.state.database) as conn:
        return read_role_state(conn, device["user_id"])


@router.put("/role-state")
def set_role_state(settings: RoleSettings, request: Request, admin: Admin) -> dict:
    user_id = admin["user_id"]
    with connect(request.app.state.database, write=True, on_commit=request.app.state.events.wake) as conn:
        save_role_state(conn, user_id, settings)
        state = read_role_state(conn, user_id)
        conn.execute(
            "INSERT INTO events(user_id, conversation_id, kind, payload) VALUES (?, ?, 'role_state.changed', ?)",
            (user_id, conversation_for_user(conn, user_id), json.dumps({"revision": state["revision"]})),
        )
        return state


@router.get("/conversations/{conversation_id}/history")
def history(conversation_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database) as conn:
        require_conversation(conn, conversation_id, device)
        rows = conn.execute(
            """SELECT id AS message_id, sequence, body AS text, status, created_at,
                      role, reply_to_message_id, failure_code, source
               FROM messages WHERE conversation_id = ? ORDER BY sequence""",
            (conversation_id,),
        )
        _, cursor = bounds(conn, device["user_id"])
        avatar = conn.execute("SELECT avatar_visible FROM devices WHERE id = ?", (device["id"],)).fetchone()
        applied = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM device_actions WHERE device_id = ? AND executed_at IS NOT NULL",
            (device["id"],),
        ).fetchone()[0]
        actions = conn.execute(
            """SELECT id AS action_id, kind, expires_at FROM device_actions
               WHERE device_id = ? AND executed_at IS NULL AND expires_at > unixepoch() ORDER BY id""",
            (device["id"],),
        ).fetchall()
        return {"messages": [dict(row) for row in rows], "event_cursor": cursor,
                "avatar_visible": bool(avatar["avatar_visible"]), "avatar_action_id": applied,
                "actions": [dict(row) for row in actions],
                "role_state": read_role_state(conn, device["user_id"])}


@router.post("/messages", status_code=202)
def submit(body: MessageSubmission, request: Request, device: Device) -> dict:
    with connect(request.app.state.database, write=True, on_commit=request.app.state.events.wake) as conn:
        require_conversation(conn, body.conversation_id, device)
        existing = conn.execute(
            """SELECT id, body, status FROM messages
               WHERE conversation_id = ? AND client_message_id = ?""",
            (body.conversation_id, body.client_message_id),
        ).fetchone()
        if existing:
            if existing["body"] != body.text:
                raise HTTPException(409, "同一消息 ID 不能提交不同正文")
            return {"message_id": existing["id"], "status": existing["status"]}

        check_message_limits(conn, body.conversation_id, device["id"],
                             request.app.state.max_user_messages, request.app.state.message_rate)

        row = queue_message(
            conn, user_id=device["user_id"], conversation_id=body.conversation_id, device_id=device["id"],
            client_id=body.client_message_id, text=body.text, source="web",
        )
    logger.info("job message_id=%s source=web status=pending", row["id"])
    return {"message_id": row["id"], "status": row["status"]}


@router.post("/messages/{message_id}/retry", status_code=202)
def retry(message_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database, write=True, on_commit=request.app.state.events.wake) as conn:
        row = conn.execute(
            """SELECT messages.status, messages.conversation_id, messages.failure_code FROM messages
               JOIN conversations ON conversations.id = messages.conversation_id
               WHERE messages.id = ? AND conversations.user_id = ? AND messages.role = 'user'""",
            (message_id, device["user_id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "消息不存在")
        if row["status"] == "completed":
            raise HTTPException(409, "消息已有回复")
        if row["failure_code"] == CONTEXT_TOO_LONG:
            raise HTTPException(409, SHORTEN_INPUT)
        if row["status"] == "failed":
            conn.execute("UPDATE jobs SET status = 'pending', lease_expires_at = NULL WHERE message_id = ?",
                         (message_id,))
            conn.execute("UPDATE messages SET status = 'pending' WHERE id = ?", (message_id,))
            conn.execute(
                """INSERT INTO events (user_id, conversation_id, kind, payload)
                   VALUES (?, ?, 'reply.queued', ?)""",
                (device["user_id"], row["conversation_id"], json.dumps({"message_id": message_id})),
            )
            return {"message_id": message_id, "status": "pending"}
        return {"message_id": message_id, "status": row["status"]}
