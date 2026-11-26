import asyncio
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from .event_store import BATCH_SIZE, prune, read_live_batch, replay
from .messages import Device

router = APIRouter(prefix="/api")
POLL_SECONDS = 2.5
HEARTBEAT_SECONDS = 10
PRUNE_INTERVAL = 3600
QUEUE_SIZE = 256
logger = logging.getLogger(__name__)


@dataclass(eq=False)
class Subscriber:
    user_id: int
    device_id: int
    queue: asyncio.Queue[sqlite3.Row | str]

    def close(self, reason: str) -> None:
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(reason)


class EventDispatcher:
    def __init__(self, database: Path, cursor: int):
        self.database = database
        self.cursor = cursor
        self.loop = asyncio.get_running_loop()
        self.changed = asyncio.Event()
        self.subscribers: set[Subscriber] = set()
        self.presence_lock = Lock()
        self.stopping = False

    def wake(self) -> None:
        self.loop.call_soon_threadsafe(self.changed.set)

    @contextmanager
    def subscribe(self, user_id: int, device_id: int) -> Iterator[Subscriber]:
        subscriber = Subscriber(user_id, device_id, asyncio.Queue(maxsize=QUEUE_SIZE))
        if self.stopping:
            subscriber.close("close")
        else:
            with self.presence_lock:
                self.subscribers.add(subscriber)
        try:
            yield subscriber
        finally:
            with self.presence_lock:
                self.subscribers.discard(subscriber)

    def is_online(self, user_id: int, device_id: int) -> bool:
        with self.presence_lock:
            return any(sub.user_id == user_id and sub.device_id == device_id for sub in self.subscribers)

    def close_subscriber(self, subscriber: Subscriber, reason: str) -> None:
        subscriber.close(reason)
        with self.presence_lock:
            self.subscribers.discard(subscriber)

    def stop(self) -> None:
        self.stopping = True
        self.changed.set()
        for subscriber in tuple(self.subscribers):
            self.close_subscriber(subscriber, "close")

    async def run(self) -> None:
        next_prune = self.loop.time() + PRUNE_INTERVAL
        while not self.stopping:
            try:
                await asyncio.wait_for(self.changed.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
            if self.stopping:
                break
            self.changed.clear()
            try:
                if self.loop.time() >= next_prune:
                    next_prune = self.loop.time() + PRUNE_INTERVAL
                    await asyncio.to_thread(prune, self.database)
                await self.dispatch()
            except sqlite3.Error:
                logger.exception("Event dispatch or retention failed")

    async def dispatch(self) -> None:
        while not self.stopping:
            checked = tuple(self.subscribers)
            active, rows = await asyncio.to_thread(read_live_batch, self.database, self.cursor)
            for subscriber in checked:
                if subscriber in self.subscribers and subscriber.device_id not in active:
                    self.close_subscriber(subscriber, "device.revoked")
            for row in rows:
                self.cursor = row["id"]
                if not row["deliverable"]:
                    continue
                for subscriber in tuple(self.subscribers):
                    if subscriber.user_id != row["user_id"] or row["target_device_id"] not in (
                        None, subscriber.device_id,
                    ):
                        continue
                    try:
                        subscriber.queue.put_nowait(row)
                    except asyncio.QueueFull:
                        self.close_subscriber(subscriber, "close")
            if len(rows) < BATCH_SIZE:
                return


def format_event(row: sqlite3.Row) -> str:
    return f"id: {row['id']}\nevent: {row['kind']}\ndata: {row['payload']}\n\n"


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
        dispatcher = request.app.state.events
        with dispatcher.subscribe(device["user_id"], device["id"]) as subscriber:
            yield "retry: 1000\n\n"
            while True:
                control, rows = await asyncio.to_thread(
                    replay, dispatcher.database, device["user_id"], device["id"], cursor,
                )
                if control:
                    yield f"event: {control}\ndata: {{}}\n\n"
                    return
                for row in rows:
                    cursor = row["id"]
                    if row["expires_at"] is None or row["expires_at"] > time():
                        yield format_event(row)
                if len(rows) < BATCH_SIZE:
                    break
            while True:
                try:
                    row = await asyncio.wait_for(subscriber.queue.get(), HEARTBEAT_SECONDS)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                if isinstance(row, str):
                    if row != "close":
                        yield f"event: {row}\ndata: {{}}\n\n"
                    return
                if row["id"] > cursor:
                    cursor = row["id"]
                    if row["expires_at"] is None or row["expires_at"] > time():
                        yield format_event(row)

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )
