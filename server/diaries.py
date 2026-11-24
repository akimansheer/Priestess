import asyncio
import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .database import connect
from .diary_store import (
    ISO_DAY, RECALL_CUE, DiaryBatch, DiaryResult, claim_diary, current_style, diary_lookup_day,
    enable_style, enqueue_diary, finish_diary, restore_previous,
)
from .memories import Admin, save_memory, search_parameters, search_terms
from .messages import Device
from .summaries import ELIGIBLE_HISTORY, SUMMARY_SOURCE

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
            """SELECT j.id, j.local_date, j.status, d.body, g.body AS growth, g.status AS growth_status,
                      v.version, coalesce(v.version=h.version,0) AS current_style
               FROM background_jobs j LEFT JOIN diary_entries d ON d.job_id=j.id
               LEFT JOIN diary_growth g ON g.job_id=j.id
               LEFT JOIN growth_versions v ON v.job_id=j.id LEFT JOIN growth_heads h ON h.user_id=j.user_id
               WHERE j.user_id=:uid AND (v.version=h.version OR j.id IN (
                   SELECT id FROM background_jobs WHERE user_id=:uid ORDER BY local_date DESC LIMIT 30
               )) ORDER BY j.local_date DESC""", {"uid": device["user_id"]},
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


class Evidence(BaseModel):
    message_id: int = Field(strict=True, gt=0)
    start: int = Field(strict=True, ge=0)
    quote: str = Field(min_length=1, max_length=160)


class GrowthAction(BaseModel):
    action: Literal["memory", "persona", "rollback"]
    version: int | None = Field(default=None, strict=True, gt=0)
    preview: str | None = Field(default=None, max_length=64)
    evidence: list[Evidence] = Field(default_factory=list, max_length=3)


def growth_preview(conn: sqlite3.Connection, job_id: int, user_id: int) -> dict:
    row = conn.execute(
        """SELECT g.body, g.status, j.attempt, j.local_date, u.growth_revision
           FROM diary_growth g JOIN background_jobs j ON j.id=g.job_id JOIN users u ON u.id=j.user_id
           WHERE j.id=? AND u.id=?""", (job_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "成长建议已失效，请刷新日记")
    current = current_style(conn, user_id)
    sources = [dict(source) for source in conn.execute(
        f"""SELECT m.id, m.body, m.created_at FROM diary_sources s JOIN messages m ON m.id=s.message_id
            JOIN conversations c ON c.id=m.conversation_id WHERE s.job_id=? AND c.user_id=?
            AND {ELIGIBLE_HISTORY} AND {SUMMARY_SOURCE} ORDER BY m.sequence, m.id""", (job_id, user_id),
    )]
    bodies = {source["id"]: source["body"] for source in sources}
    evidence = [{"message_id": mid, "start": start, "quote": bodies[mid][start:start+length]}
                for mid, start, length in conn.execute(
                    "SELECT message_id, start, length FROM growth_evidence WHERE job_id=? ORDER BY message_id, start, length",
                    (job_id,)) if mid in bodies]
    # attempt increases on every claim, including regeneration under the same job ID.
    snapshot = [user_id, job_id, list(row), sources, evidence, current["version"] if current else None]
    token = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()
    return {"candidate": row["body"], "date": row["local_date"], "current_style": current["body"] if current else None,
            "current_version": current["version"] if current else None, "next_style": row["body"],
            "sources": sources, "evidence": evidence, "preview": token}


@router.get("/{job_id}/growth")
def preview_growth(job_id: int, request: Request, device: Device) -> dict:
    with connect(request.app.state.database) as conn:
        preview = growth_preview(conn, job_id, device["user_id"])
        if not device["is_admin"]:
            preview["sources"] = []
        return preview


@router.post("/{job_id}/growth")
def update_growth(job_id: int, payload: GrowthAction, request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database, write=True) as conn:
        if not conn.execute(
            "SELECT 1 FROM devices WHERE id=? AND user_id=? AND is_admin=1 AND revoked_at IS NULL",
            (admin["id"], admin["user_id"]),
        ).fetchone():
            raise HTTPException(403, "需要有效的管理设备")
        row = conn.execute(
            """SELECT g.body, g.status FROM diary_growth g JOIN background_jobs j ON j.id=g.job_id
               WHERE g.job_id=? AND j.user_id=?""", (job_id, admin["user_id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "成长建议已失效，请刷新日记")
        rollback = payload.action == "rollback"
        if row["status"] != ("persona" if rollback else "pending"):
            raise HTTPException(409, "成长建议状态已更新，请刷新日记")
        if not rollback:
            preview = growth_preview(conn, job_id, admin["user_id"])
            if payload.preview != preview["preview"]:
                raise HTTPException(409, "请重新打开成长建议预览")
            bodies = {source["id"]: source["body"] for source in preview["sources"]}
            spans = set()
            for ref in payload.evidence:
                body = bodies.get(ref.message_id)
                if body is None or not ref.quote.strip() or not body.startswith(ref.quote, ref.start):
                    raise HTTPException(422, "证据须为有效来源中的连续原文")
                spans.add((job_id, ref.message_id, ref.start, len(ref.quote)))
            if not spans or len(spans) != len(payload.evidence):
                raise HTTPException(422, "请选择一至三段不同的证据")
            conn.execute("DELETE FROM growth_evidence WHERE job_id=?", (job_id,))
            conn.executemany("INSERT INTO growth_evidence VALUES (?, ?, ?, ?)", spans)
        memory_id = None
        if rollback:
            current = current_style(conn, admin["user_id"])
            if (current is None or current["job_id"] != job_id
                    or payload.version is not None and payload.version != current["version"]):
                raise HTTPException(409, "只能回退当前风格版本，请刷新日记")
            conn.execute("UPDATE growth_versions SET status='rolled_back' WHERE job_id=?", (job_id,))
            restore_previous(conn, admin["user_id"], current["version"])
        elif payload.action == "persona":
            enable_style(conn, admin["user_id"], job_id)
        elif payload.action == "memory":
            memory_id = save_memory(conn, admin["user_id"], "memory", row["body"])["id"]
        status = "rolled_back" if rollback else payload.action
        conn.execute("UPDATE diary_growth SET status=?, memory_id=? WHERE job_id=?", (status, memory_id, job_id))
        return {"status": status}
