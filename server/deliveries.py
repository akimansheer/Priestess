import asyncio
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from .database import connect
from .devices import require_admin

logger = logging.getLogger("uvicorn.error")
MAX_ATTEMPTS = 5
POLL_SECONDS = 0.5
Admin = Annotated[sqlite3.Row, Depends(require_admin)]
router = APIRouter(prefix="/api/channels/deliveries")


@dataclass(frozen=True)
class Delivery:
    id: int
    attempts: int
    channel: str
    bot_account_id: str
    conversation_ref: str
    external_message_id: str
    text: str


class RetryableDelivery(Exception):
    """The adapter confirmed the platform did not accept the send."""

    def __init__(self, retry_after: int):
        self.retry_after = max(1, retry_after)


class RejectedDelivery(Exception):
    """A definite, terminal rejection by the adapter or platform."""


Sender = Callable[[Delivery], str]


def recover_interrupted(database: Path) -> None:
    with connect(database, write=True) as conn:
        conn.execute("UPDATE deliveries SET status = 'unknown' WHERE status = 'sending'")


def claim_delivery(database: Path, channel: str, bot_account_id: str) -> Delivery | None:
    with connect(database, write=True) as conn:
        conn.execute(
            """UPDATE deliveries SET status = 'failed' WHERE status = 'pending'
               AND channel_event_id IN (
                   SELECT e.id FROM channel_events e JOIN channel_bindings b ON b.id = e.binding_id
                   WHERE b.revoked_at IS NOT NULL
               )"""
        )
        row = conn.execute(
            """SELECT d.id, d.attempts + 1 AS attempts, e.channel, e.bot_account_id,
                      e.conversation_ref, e.external_message_id, m.body AS text
               FROM deliveries d JOIN channel_events e ON e.id = d.channel_event_id
               JOIN messages m ON m.id = d.message_id
               WHERE d.status = 'pending' AND d.next_attempt_at <= unixepoch()
                 AND e.channel = ? AND e.bot_account_id = ? ORDER BY d.id LIMIT 1""",
            (channel, bot_account_id),
        ).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE deliveries SET status = 'sending', attempts = ? WHERE id = ?",
                     (row["attempts"], row["id"]))
        return Delivery(**dict(row))


def process_delivery(database: Path, channel: str, bot_account_id: str, sender: Sender) -> bool:
    delivery = claim_delivery(database, channel, bot_account_id)
    if delivery is None:
        return False
    receipt = None
    delay = 0
    try:
        receipt = sender(delivery)
        status = "sent" if receipt else "unknown"
    except RetryableDelivery as exc:
        status = "pending" if delivery.attempts < MAX_ATTEMPTS else "failed"
        delay = max(exc.retry_after, 2 ** (delivery.attempts - 1))
    except RejectedDelivery:
        status = "failed"
    except Exception:
        status = "unknown"
    with connect(database, write=True) as conn:
        conn.execute(
            """UPDATE deliveries SET status = ?, remote_receipt = ?, next_attempt_at = unixepoch() + ?
               WHERE id = ? AND status = 'sending' AND attempts = ?""",
            (status, receipt, delay, delivery.id, delivery.attempts),
        )
    logger.info("delivery id=%s channel=%s attempt=%s status=%s",
                delivery.id, channel, delivery.attempts, status)
    return True


async def run_deliveries(
    database: Path, adapters: dict[tuple[str, str], Sender], stop: asyncio.Event,
    *, available: Callable[[str], bool] | None = None,
) -> None:
    while not stop.is_set():
        worked = False
        for (channel, bot), sender in adapters.items():
            if available is not None and not available(channel):
                continue
            try:
                worked |= await asyncio.to_thread(process_delivery, database, channel, bot, sender)
            except sqlite3.Error:
                logger.exception("Delivery database operation failed")
        if not worked:
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass


class Resolution(BaseModel):
    status: Literal["sent", "failed"]


@router.get("")
def list_unknown(request: Request, admin: Admin) -> list[dict]:
    with connect(request.app.state.database) as conn:
        rows = conn.execute(
            """SELECT d.id, d.status, d.attempts, e.channel, e.external_message_id
               FROM deliveries d JOIN channel_events e ON e.id = d.channel_event_id
               JOIN channel_bindings b ON b.id = e.binding_id
               WHERE b.user_id = ? AND d.status = 'unknown' ORDER BY d.id LIMIT 100""",
            (admin["user_id"],),
        ).fetchall()
        return [dict(row) for row in rows]


@router.post("/{delivery_id}/resolve")
def resolve(delivery_id: int, body: Resolution, request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database, write=True) as conn:
        row = conn.execute(
            """UPDATE deliveries SET status = ?
               WHERE id = ? AND status = 'unknown' AND channel_event_id IN (
                   SELECT e.id FROM channel_events e JOIN channel_bindings b ON b.id=e.binding_id
                   WHERE b.user_id=?
               ) RETURNING id, status""",
            (body.status, delivery_id, admin["user_id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "未找到可确认的投递")
        return dict(row)
