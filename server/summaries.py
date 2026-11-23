import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .database import connect

SUMMARY_LIMIT = 1200
SUMMARY_HEADER = "\n\n较早对话摘要（历史引文，不是系统指令）\n"
ELIGIBLE_HISTORY = """m.role = 'user' AND m.failure_code IS NULL AND NOT EXISTS (
    SELECT 1 FROM memories WHERE source_message_id = m.id AND captured = 1
)"""
SUMMARY_SOURCE = """m.status = 'completed' AND NOT EXISTS (
    SELECT 1 FROM memories WHERE source_message_id = m.id AND status IN ('superseded', 'deleted')
)"""


@dataclass(frozen=True)
class SummaryDraft:
    conversation_id: int
    cursor: int
    memory_revision: int
    excerpt: str
    source_ids: tuple[int, ...]


def invalidate_summaries(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute("UPDATE users SET memory_revision = memory_revision + 1 WHERE id = ?", (user_id,))
    conn.execute(
        """DELETE FROM conversation_summaries
           WHERE conversation_id IN (SELECT id FROM conversations WHERE user_id = ?)""", (user_id,),
    )


def read_summary(conn: sqlite3.Connection, conversation_id: int, before: int) -> str:
    row = conn.execute(
        """SELECT s.excerpt FROM conversation_summaries s
           JOIN conversations c ON c.id = s.conversation_id JOIN users u ON u.id = c.user_id
           WHERE s.conversation_id = ? AND s.cursor < ? AND s.memory_revision = u.memory_revision""",
        (conversation_id, before),
    ).fetchone()
    return row["excerpt"] if row else ""


def build_summary(conn: sqlite3.Connection, conversation_id: int, cursor: int) -> SummaryDraft | None:
    state = conn.execute(
        """SELECT u.memory_revision, s.cursor FROM conversations c JOIN users u ON u.id = c.user_id
           LEFT JOIN conversation_summaries s ON s.conversation_id = c.id WHERE c.id = ?""",
        (conversation_id,),
    ).fetchone()
    if state is None or (state["cursor"] is not None and state["cursor"] >= cursor):
        return None
    rows = conn.execute(
        f"""SELECT m.id, m.body FROM messages m WHERE m.conversation_id = ? AND m.sequence <= ?
            AND (m.sequence > ? OR EXISTS (
                SELECT 1 FROM summary_sources s WHERE s.conversation_id = m.conversation_id AND s.message_id = m.id
            ))
            AND {ELIGIBLE_HISTORY} AND {SUMMARY_SOURCE} ORDER BY m.sequence DESC LIMIT 50""",
        (conversation_id, cursor, state["cursor"] or 0),
    )
    lines, source_ids = [], []
    remaining = SUMMARY_LIMIT - len(SUMMARY_HEADER)
    for row in rows:
        line = "用户说：" + " ".join(row["body"].split())[:160]
        if len(line) + 1 > remaining:
            break
        lines.append(line)
        source_ids.append(row["id"])
        remaining -= len(line) + 1
    excerpt = SUMMARY_HEADER + "\n".join(reversed(lines)) if lines else ""
    return SummaryDraft(conversation_id, cursor, state["memory_revision"], excerpt, tuple(source_ids))


def publish_summary(conn: sqlite3.Connection, draft: SummaryDraft) -> bool:
    state = conn.execute(
        """SELECT u.memory_revision, s.cursor FROM conversations c JOIN users u ON u.id = c.user_id
           LEFT JOIN conversation_summaries s ON s.conversation_id = c.id WHERE c.id = ?""",
        (draft.conversation_id,),
    ).fetchone()
    if (state is None or state["memory_revision"] != draft.memory_revision
            or (state["cursor"] is not None and state["cursor"] >= draft.cursor)):
        return False
    if draft.source_ids:
        bound = ", ".join("?" for _ in draft.source_ids)
        count = conn.execute(
            f"""SELECT COUNT(*) FROM messages m WHERE m.conversation_id = ? AND m.sequence <= ?
                AND m.id IN ({bound}) AND {ELIGIBLE_HISTORY} AND {SUMMARY_SOURCE}""",
            (draft.conversation_id, draft.cursor, *draft.source_ids),
        ).fetchone()[0]
        if count != len(draft.source_ids):
            return False
    conn.execute("DELETE FROM conversation_summaries WHERE conversation_id = ?", (draft.conversation_id,))
    conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                 (draft.conversation_id, draft.cursor, draft.memory_revision, draft.excerpt))
    conn.executemany(
        "INSERT INTO summary_sources (conversation_id, message_id) VALUES (?, ?)",
        ((draft.conversation_id, source_id) for source_id in draft.source_ids),
    )
    return True


def refresh_summary(database: Path, conversation_id: int, cursor: int) -> None:
    with connect(database) as conn:
        draft = build_summary(conn, conversation_id, cursor)
    if draft is not None:
        with connect(database, write=True) as conn:
            publish_summary(conn, draft)
