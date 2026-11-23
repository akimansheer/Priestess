import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .database import connect
from .diary_store import (
    ISO_DAY, RECALL_CUE, DiaryBatch, DiaryResult, claim_diary, diary_lookup_day, enqueue_diary, finish_diary,
)
from .memories import Admin, save_memory, search_parameters, search_terms
from .messages import Device

router = APIRouter(prefix="/api/diaries")
logger = logging.getLogger("uvicorn.error")
DiaryGenerator = Callable[[DiaryBatch], DiaryResult]


def diary_context(conn: sqlite3.Connection, conversation_id: int, text: str, memory_chars: int) -> list[str]:
    if not RECALL_CUE.search(text):
        return []
    user = conn.execute(
        "SELECT u.id, u.timezone FROM conversations c JOIN users u ON u.id=c.user_id WHERE c.id=?",
        (conversation_id,),
    ).fetchone()
    remaining = min(600, 1200 - memory_chars)
    if not user or remaining < 40:
        return []
    day = diary_lookup_day(text, user["timezone"])
    terms = []
    if day:
        rows = conn.execute(
            """SELECT j.local_date, d.body FROM diary_entries d JOIN background_jobs j ON j.id=d.job_id
               WHERE j.user_id=? AND j.local_date=?""", (user["id"], day),
        )
    else:
        topic = RECALL_CUE.sub(" ", ISO_DAY.sub(" ", text))
        terms = sorted(search_terms(topic), key=lambda item: item[1], reverse=True)
        values, params = search_parameters(topic)
        if not params:
            return []
        rows = conn.execute(
            rf"""WITH terms(pattern, weight) AS (VALUES {values})
                SELECT j.local_date, d.body FROM diary_entries d JOIN background_jobs j ON j.id=d.job_id
                JOIN terms ON d.body LIKE terms.pattern ESCAPE '\'
                WHERE j.user_id=? GROUP BY j.id ORDER BY SUM(terms.weight) DESC, j.local_date DESC LIMIT 2""",
            (*params, user["id"]),
        )
    result = []
    for day, body in rows:
        # Preserve capacity for the second result and keep the relevant passage in the excerpt.
        budget = min(remaining - 1, 299)
        if budget < 40:
            break
        width = budget - 40
        start = 0
        if len(body) > width:
            folded = body.lower()
            for term, _ in terms:
                if (index := folded.find(term)) >= 0:
                    start = max(0, index - width // 4)
                    break
        while True:
            excerpt = json.dumps({"日期": day, "摘录": body[start:start + width]}, ensure_ascii=False)
            if len(excerpt) <= budget:
                break
            width -= len(excerpt) - budget
            width = max(0, width)
        result.append(excerpt)
        remaining -= len(excerpt) + 1
    return result


def schedule_diaries(database: Path) -> None:
    moment = datetime.now(UTC)
    with connect(database, write=True) as conn:
        for user_id, timezone in conn.execute("SELECT id, timezone FROM users").fetchall():
            enqueue_diary(conn, user_id, timezone, moment)


def process_diary(database: Path, generate: DiaryGenerator) -> bool:
    with connect(database, write=True) as conn:
        batch = claim_diary(conn)
    if batch is None:
        return False
    result = None
    if batch.sources:
        try:
            result = generate(batch)
        except Exception as exc:
            logger.warning("diary_generation_failed job_id=%s error_type=%s", batch.job_id, type(exc).__name__)
    with connect(database, write=True) as conn:
        finish_diary(conn, batch, result)
    return True


async def run_diaries(database: Path, generate: DiaryGenerator | None, stop: asyncio.Event, *,
                      proactive_tick: Callable[[], bool] | None = None) -> None:
    next_schedule = 0.0
    next_proactive = 0.0
    while not stop.is_set():
        try:
            if generate is not None and monotonic() >= next_schedule:
                await asyncio.to_thread(schedule_diaries, database)
                next_schedule = monotonic() + 60
            if proactive_tick is not None and not stop.is_set() and monotonic() >= next_proactive:
                await asyncio.to_thread(proactive_tick)
                next_proactive = monotonic() + 5
            if generate is not None and not stop.is_set() and await asyncio.to_thread(process_diary, database, generate):
                continue
        except sqlite3.Error:
            logger.exception("Background worker database operation failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass


@router.get("")
def list_diaries(request: Request, device: Device) -> list[dict]:
    with connect(request.app.state.database) as conn:
        return [dict(row) for row in conn.execute(
            """SELECT j.id, j.local_date, j.status, d.body, g.body AS growth, g.status AS growth_status
               FROM background_jobs j LEFT JOIN diary_entries d ON d.job_id=j.id
               LEFT JOIN diary_growth g ON g.job_id=j.id
               WHERE j.user_id=? ORDER BY j.local_date DESC LIMIT 30""", (device["user_id"],),
        )]


@router.post("/queue")
def queue_latest(request: Request, admin: Admin) -> dict:
    if not request.app.state.diary_enabled:
        raise HTTPException(503, "使用 DeepSeek 模型后可生成日记")
    user_id = admin["user_id"]
    with connect(request.app.state.database, write=True) as conn:
        timezone = conn.execute("SELECT timezone FROM users WHERE id=?", (user_id,)).fetchone()[0]
        job_id = enqueue_diary(conn, user_id, timezone, datetime.now(UTC), retry=True)
    return {"job_id": job_id}


@router.post("/{job_id}/retry")
def retry_diary(job_id: int, request: Request, admin: Admin) -> dict:
    if not request.app.state.diary_enabled:
        raise HTTPException(503, "使用 DeepSeek 模型后可生成日记")
    with connect(request.app.state.database, write=True) as conn:
        if not conn.execute(
            "UPDATE background_jobs SET status='pending' WHERE id=? AND user_id=? AND status='failed'",
            (job_id, admin["user_id"]),
        ).rowcount:
            raise HTTPException(404, "未找到可重试的日记任务")
    return {"status": "pending"}


class GrowthAction(BaseModel):
    action: Literal["memory", "persona", "rollback"]


@router.post("/{job_id}/growth")
def update_growth(job_id: int, payload: GrowthAction, request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database, write=True) as conn:
        row = conn.execute(
            """SELECT g.body, g.status FROM diary_growth g JOIN background_jobs j ON j.id=g.job_id
               WHERE g.job_id=? AND j.user_id=?""", (job_id, admin["user_id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "成长建议不存在")
        rollback = payload.action == "rollback"
        if row["status"] != ("persona" if rollback else "pending"):
            raise HTTPException(409, "成长建议状态已更新")
        memory_id = None
        if payload.action == "memory":
            memory_id = save_memory(conn, admin["user_id"], "memory", row["body"])["id"]
        status = "rolled_back" if rollback else payload.action
        conn.execute("UPDATE diary_growth SET status=?, memory_id=? WHERE job_id=?", (status, memory_id, job_id))
        return {"status": status}
