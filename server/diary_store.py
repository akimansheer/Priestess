import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from .role_state import local_datetime
from .summaries import ELIGIBLE_HISTORY, SUMMARY_SOURCE

DIARY_LIMIT = 900
GROWTH_LIMIT = 240
CHUNK_ROWS = 5
SOURCE_LIMIT = 240
DIARY_LEASE_SECONDS = 150
RECALL_CUE = re.compile(r"回顾|回忆|复盘|日记|还记得")
ISO_DAY = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")


@dataclass(frozen=True)
class DiaryBatch:
    job_id: int
    attempt: int
    revision: int
    local_date: str
    draft: str
    sources: tuple[tuple[int, int, str], ...]
    has_more: bool


@dataclass(frozen=True)
class DiaryResult:
    diary: str
    growth: str = ""


def enqueue_diary(conn: sqlite3.Connection, user_id: int, timezone: str, moment: datetime, *,
                  retry: bool = False) -> int | None:
    local = local_datetime(timezone, moment)
    day = local.date() - timedelta(days=1)
    begin = int(datetime.combine(day, time.min, local.tzinfo).timestamp())
    end = int(datetime.combine(local.date(), time.min, local.tzinfo).timestamp())
    if not conn.execute(
        f"""SELECT 1 FROM messages m JOIN conversations c ON c.id=m.conversation_id
            WHERE c.user_id=? AND m.created_at>=? AND m.created_at<?
            AND {ELIGIBLE_HISTORY} AND {SUMMARY_SOURCE} LIMIT 1""",
        (user_id, begin, end),
    ).fetchone():
        return None
    conn.execute(
        """INSERT INTO background_jobs(user_id, local_date, start_at, end_at) VALUES (?, ?, ?, ?)
           ON CONFLICT(user_id, local_date) DO NOTHING""",
        (user_id, day.isoformat(), begin, end),
    )
    if retry:
        conn.execute(
            "UPDATE background_jobs SET status='pending' WHERE user_id=? AND local_date=? AND status='failed'",
            (user_id, day.isoformat()),
        )
    return conn.execute("SELECT id FROM background_jobs WHERE user_id=? AND local_date=?",
                        (user_id, day.isoformat())).fetchone()[0]


def claim_diary(conn: sqlite3.Connection) -> DiaryBatch | None:
    # Ingress and this claim share BEGIN IMMEDIATE. Requests queued before the claim take priority.
    job = conn.execute(
        """SELECT j.*, u.memory_revision FROM background_jobs j JOIN users u ON u.id=j.user_id
           WHERE (j.status='pending' OR (j.status='running' AND j.lease_until<=unixepoch())) AND NOT EXISTS (
               SELECT 1 FROM jobs WHERE status IN ('pending','running')
           ) ORDER BY j.id LIMIT 1""",
    ).fetchone()
    if job is None:
        return None
    rows = conn.execute(
        f"""SELECT m.id, m.sequence, m.body FROM messages m JOIN conversations c ON c.id=m.conversation_id
            WHERE c.user_id=? AND m.sequence>? AND m.created_at>=? AND m.created_at<?
            AND {ELIGIBLE_HISTORY} AND {SUMMARY_SOURCE}
            ORDER BY m.sequence LIMIT ?""",
        (job["user_id"], job["cursor"], job["start_at"], job["end_at"], CHUNK_ROWS + 1),
    ).fetchall()
    attempt = job["attempt"] + 1
    conn.execute(
        "UPDATE background_jobs SET status='running', attempt=?, lease_until=unixepoch()+? WHERE id=?",
        (attempt, DIARY_LEASE_SECONDS, job["id"]),
    )
    sources = tuple(
        (row["id"], row["sequence"], "".join(c for c in " ".join(row["body"].split()) if c.isprintable())[:SOURCE_LIMIT])
        for row in rows[:CHUNK_ROWS]
    )
    return DiaryBatch(job["id"], attempt, job["memory_revision"], job["local_date"],
                      job["draft"], sources, len(rows) > CHUNK_ROWS)


def finish_diary(conn: sqlite3.Connection, batch: DiaryBatch, result: DiaryResult | None) -> bool:
    job = conn.execute(
        """SELECT j.*, u.memory_revision FROM background_jobs j JOIN users u ON u.id=j.user_id
           WHERE j.id=? AND j.status='running' AND j.attempt=?""",
        (batch.job_id, batch.attempt),
    ).fetchone()
    if job is None:
        return False
    source_ids = [source[0] for source in batch.sources]
    if not batch.has_more:
        invalid = conn.execute(
            f"""SELECT s.message_id FROM diary_sources s JOIN messages m ON m.id=s.message_id
                WHERE s.job_id=? AND NOT ({ELIGIBLE_HISTORY} AND {SUMMARY_SOURCE}) LIMIT 1""",
            (batch.job_id,),
        ).fetchone()
        if invalid is not None:
            withdraw_diary_sources(conn, invalid["message_id"])
            return False
    if job["memory_revision"] != batch.revision or any(conn.execute(
        f"""SELECT 1 FROM messages m JOIN conversations c ON c.id=m.conversation_id
            WHERE m.id=? AND c.user_id=? AND {ELIGIBLE_HISTORY} AND {SUMMARY_SOURCE}""",
        (source_id, job["user_id"]),
    ).fetchone() is None for source_id in source_ids):
        conn.execute("UPDATE background_jobs SET status='pending', lease_until=NULL WHERE id=?", (batch.job_id,))
        return False
    body = clean_text(result.diary, DIARY_LIMIT) if result is not None else ""
    if batch.sources and not body:
        conn.execute("UPDATE background_jobs SET status='failed', lease_until=NULL WHERE id=?", (batch.job_id,))
        return False
    if batch.sources:
        conn.executemany("INSERT INTO diary_sources(job_id, message_id) VALUES (?, ?)",
                         ((batch.job_id, source_id) for source_id in source_ids))
    cursor = batch.sources[-1][1] if batch.sources else job["cursor"]
    draft = body or job["draft"]
    conn.execute("UPDATE background_jobs SET status=?, cursor=?, draft=?, lease_until=NULL WHERE id=?",
                 ("pending" if batch.has_more else "completed", cursor, draft if batch.has_more else "", batch.job_id))
    if not batch.has_more and draft:
        conn.execute("INSERT INTO diary_entries(job_id, body) VALUES (?, ?)", (batch.job_id, draft))
        growth = clean_text(result.growth, GROWTH_LIMIT) if result else ""
        if growth:
            conn.execute("INSERT INTO diary_growth(job_id, body) VALUES (?, ?)", (batch.job_id, growth))
    return True


def clean_text(text: str, limit: int) -> str:
    return "".join(c for c in text if c.isprintable() or c == "\n").strip()[:limit].rstrip()


def withdraw_diary_sources(conn: sqlite3.Connection, message_id: int | None) -> None:
    if message_id is None:
        return
    for (job_id,) in conn.execute("SELECT job_id FROM diary_sources WHERE message_id=?", (message_id,)).fetchall():
        conn.execute(
            """WITH RECURSIVE lineage(id) AS (
                   SELECT memory_id FROM diary_growth WHERE job_id=? AND memory_id IS NOT NULL
                   UNION ALL SELECT m.id FROM memories m JOIN lineage ON m.replaces_id=lineage.id
               ) UPDATE memories SET status='deleted', updated_at=unixepoch()
               WHERE id IN (SELECT id FROM lineage) AND status IN ('active','pending')""", (job_id,),
        )
        conn.execute("DELETE FROM diary_growth WHERE job_id=?", (job_id,))
        conn.execute("DELETE FROM diary_entries WHERE job_id=?", (job_id,))
        conn.execute("DELETE FROM diary_sources WHERE job_id=?", (job_id,))
        conn.execute(
            "UPDATE background_jobs SET status='pending', cursor=0, draft='', lease_until=NULL WHERE id=?", (job_id,),
        )


def active_growth(conn: sqlite3.Connection, conversation_id: int) -> str:
    row = conn.execute(
        """SELECT g.body FROM diary_growth g JOIN background_jobs j ON j.id=g.job_id
           JOIN conversations c ON c.user_id=j.user_id
           WHERE c.id=? AND g.status='persona' ORDER BY j.local_date DESC LIMIT 1""",
        (conversation_id,),
    ).fetchone()
    return row["body"] if row else ""


def diary_lookup_day(text: str, timezone: str, moment: datetime | None = None) -> str | None:
    day = local_datetime(timezone, moment or datetime.now(UTC)).date()
    if match := ISO_DAY.search(text):
        try:
            return date.fromisoformat(match[0]).isoformat()
        except ValueError:
            return None
    for cue, offset in (("前天", 2), ("昨天", 1), ("今天", 0)):
        if cue in text:
            return (day - timedelta(days=offset)).isoformat()
    return None
