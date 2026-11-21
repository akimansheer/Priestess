import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from .database import connect
from .messages import Device

router = APIRouter(prefix="/api")
REPLAY_LIMIT = 1000
BATCH_SIZE = 100
POLL_SECONDS = 0.4
HEARTBEAT_POLLS = 25


def read_batch(database: Path, user_id: int, device_id: int, cursor: int):
    with connect(database) as conn:
        active = conn.execute(
            "SELECT 1 FROM devices WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
            (device_id, user_id),
        ).fetchone()
        if not active:
            return "device.revoked", []
        latest = conn.execute(
            "SELECT COALESCE(MAX(id), 0) FROM events WHERE user_id = ?", (user_id,),
        ).fetchone()[0]
        floor = conn.execute(
            "SELECT id FROM events WHERE user_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?",
            (user_id, REPLAY_LIMIT),
        ).fetchone()
        if cursor > latest or (floor and cursor < floor["id"]):
            return "stream.reset", []
        rows = conn.execute(
            """SELECT id, kind, payload FROM events WHERE user_id = ? AND id > ?
               AND (target_device_id IS NULL OR target_device_id = ?)
               AND (expires_at IS NULL OR expires_at > unixepoch())
               ORDER BY id LIMIT ?""",
            (user_id, cursor, device_id, BATCH_SIZE),
        ).fetchall()
        return None, rows


@router.get("/events")
async def stream_events(request: Request, device: Device, after: str = "0"):
    raw_cursor = request.headers.get("Last-Event-ID") or after
    if not raw_cursor.isascii() or not raw_cursor.isdecimal() or len(raw_cursor) > 19:
        raise HTTPException(400, "事件游标无效")
    cursor = int(raw_cursor)
    if cursor > 2**63 - 1:
        raise HTTPException(400, "事件游标无效")

    async def stream():
        nonlocal cursor
        yield "retry: 1000\n\n"
        idle_polls = 0
        while not await request.is_disconnected():
            control, rows = await asyncio.to_thread(
                read_batch, request.app.state.database, device["user_id"], device["id"], cursor,
            )
            if control:
                yield f"event: {control}\ndata: {{}}\n\n"
                return
            if rows:
                idle_polls = 0
                for row in rows:
                    cursor = row["id"]
                    yield f"id: {cursor}\nevent: {row['kind']}\ndata: {row['payload']}\n\n"
                continue
            idle_polls += 1
            if idle_polls >= HEARTBEAT_POLLS:
                yield ": heartbeat\n\n"
                idle_polls = 0
            await asyncio.sleep(POLL_SECONDS)

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
