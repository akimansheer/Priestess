import json
import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .database import connect
from .messages import Device

router = APIRouter(prefix="/api")
ACTION_TTL = 15


class ActionSubmission(BaseModel):
    kind: Literal["show", "hide"]


@router.post("/devices/{device_id}/actions", status_code=202)
def create_action(device_id: int, body: ActionSubmission, request: Request, device: Device) -> dict:
    if not device["is_admin"]:
        raise HTTPException(403, "需要管理设备")
    with connect(request.app.state.database, write=True, on_commit=request.app.state.events.wake) as conn:
        if conn.execute(
            "SELECT 1 FROM devices WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (device_id, device["user_id"]),
        ).fetchone() is None:
            raise HTTPException(404, "设备不存在")
        conn.execute(
            "INSERT INTO conversations (user_id) VALUES (?) ON CONFLICT(user_id) DO NOTHING",
            (device["user_id"],),
        )
        conversation = conn.execute(
            "SELECT id FROM conversations WHERE user_id = ?", (device["user_id"],)
        ).fetchone()
        action = conn.execute(
            """INSERT INTO device_actions (device_id, kind, expires_at)
               VALUES (?, ?, unixepoch() + ?) RETURNING id AS action_id, kind, expires_at""",
            (device_id, body.kind, ACTION_TTL),
        ).fetchone()
        conn.execute(
            """INSERT INTO events (user_id, conversation_id, kind, payload, target_device_id, expires_at)
               VALUES (?, ?, 'device.action', ?, ?, ?)""",
            (device["user_id"], conversation["id"], json.dumps(dict(action)), device_id, action["expires_at"]),
        )
        return {**dict(action), "status": "submitted"}


@router.get("/actions/{action_id}")
def action_status(action_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database) as conn:
        row = conn.execute(
            """SELECT CASE WHEN a.executed_at IS NOT NULL THEN 'executed'
                           WHEN a.expires_at <= unixepoch() OR d.revoked_at IS NOT NULL THEN 'expired'
                           ELSE 'submitted' END AS status
               FROM device_actions a JOIN devices d ON d.id = a.device_id
               WHERE a.id = ? AND d.user_id = ? AND (? OR d.id = ?)""",
            (action_id, device["user_id"], device["is_admin"], device["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "指令不存在")
        return {"action_id": action_id, "status": row["status"]}


@router.post("/actions/{action_id}/ack")
def acknowledge(action_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database, write=True) as conn:
        row: sqlite3.Row | None = conn.execute(
            """UPDATE device_actions SET executed_at = unixepoch()
               WHERE id = ? AND device_id = ? AND executed_at IS NULL AND expires_at > unixepoch()
                 AND EXISTS (SELECT 1 FROM devices WHERE id = ? AND revoked_at IS NULL)
                 AND NOT EXISTS (
                     SELECT 1 FROM device_actions newer
                     WHERE newer.device_id = ? AND newer.id > ? AND newer.executed_at IS NOT NULL
                 )
               RETURNING kind""",
            (action_id, device["id"], device["id"], device["id"], action_id),
        ).fetchone()
        if row is None:
            return {"apply": False}
        visible = row["kind"] == "show"
        conn.execute("UPDATE devices SET avatar_visible = ? WHERE id = ?", (visible, device["id"]))
        return {"apply": True, "avatar_visible": visible}
