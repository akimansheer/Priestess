import json
import re
import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, StringConstraints

from .database import connect
from .devices import require_admin
from .diary_store import withdraw_diary_sources
from .summaries import invalidate_summaries

router = APIRouter(prefix="/api/memories")
Admin = Annotated[sqlite3.Row, Depends(require_admin)]
Kind = Literal["nickname", "distance", "agreement", "memory"]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
LIMITS = {"nickname": 24, "distance": 100, "agreement": 300, "memory": 300}
NICKNAME = re.compile(
    r"(?:(?:刚才叫错了[，,]\s*)?(?:以后(?:请)?叫我|请叫我|改叫我)"
    r"|以后别叫我[\w· -]{1,24}[，,]\s*叫我)\s*([\w·-]{1,24}?)(?:吧)?[。！!]?\Z"
)
CANDIDATE = re.compile(r"(记住|我们的约定)[：:]\s*(.{1,300})\Z", re.DOTALL)
SEARCH_RUN = re.compile(r"[\u3400-\u9fff]+|[A-Za-z0-9_%\\]+")


class MemoryBody(BaseModel):
    body: Body


class NewMemory(MemoryBody):
    kind: Kind
    source_message_id: Annotated[int, Field(gt=0)] | None = None


def owned_source(conn: sqlite3.Connection, user_id: int, message_id: int) -> sqlite3.Row:
    row = conn.execute(
        """SELECT m.id AS message_id, m.body AS text, m.source, m.created_at
           FROM messages m JOIN conversations c ON c.id = m.conversation_id
           WHERE m.id = ? AND c.user_id = ? AND m.role = 'user'""",
        (message_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "来源消息不存在")
    return row


def owned_memory(conn: sqlite3.Connection, user_id: int, memory_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM memories WHERE id = ? AND user_id = ? AND status IN ('active', 'pending')",
        (memory_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "记忆条目不存在或已更新")
    return row


def save_memory(
    conn: sqlite3.Connection, user_id: int, kind: Kind, body: str, *,
    status: str = "active", source_message_id: int | None = None,
    previous: sqlite3.Row | None = None, captured: bool = False,
) -> dict:
    if len(body) > LIMITS[kind]:
        raise HTTPException(422, f"该类条目最多 {LIMITS[kind]} 字符")
    if previous is None and status == "active" and kind in ("nickname", "distance"):
        previous = conn.execute(
            "SELECT * FROM memories WHERE user_id = ? AND kind = ? AND status = 'active'",
            (user_id, kind),
        ).fetchone()
    if previous is not None:
        conn.execute("UPDATE memories SET status = 'superseded', updated_at = unixepoch() WHERE id = ?",
                     (previous["id"],))
        withdraw_diary_sources(conn, previous["source_message_id"])
    row = conn.execute(
        """INSERT INTO memories (user_id, kind, body, status, source_message_id, captured, replaces_id, revision)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
        (user_id, kind, body, status, source_message_id, captured,
         previous["id"] if previous is not None else None,
         previous["revision"] + 1 if previous is not None else 1),
    ).fetchone()
    invalidate_summaries(conn, user_id)
    return dict(row)


def capture_memory(conn: sqlite3.Connection, user_id: int, message_id: int, text: str) -> None:
    nickname = NICKNAME.fullmatch(text)
    if nickname:
        save_memory(conn, user_id, "nickname", nickname[1], source_message_id=message_id, captured=True)
        return
    candidate = CANDIDATE.fullmatch(text)
    if candidate and (body := candidate[2].strip()):
        kind = "agreement" if candidate[1] == "我们的约定" else "memory"
        save_memory(conn, user_id, kind, body, status="pending", source_message_id=message_id, captured=True)


def search_terms(text: str) -> list[tuple[str, int]]:
    terms: dict[str, int] = {}
    for match in SEARCH_RUN.finditer(text):
        run = match[0]
        if run.isascii():
            terms.setdefault(run.lower(), len(run))
        else:
            for width in (2, 3):
                for offset in range(len(run) - width + 1):
                    terms.setdefault(run[offset:offset + width], width)
    # Keep the start and end of long requests represented in the lookup.
    selected = list(terms.items())
    if len(selected) > 64:
        selected = selected[:32] + selected[-32:]
    return selected


def search_parameters(text: str) -> tuple[str, list[str | int]]:
    selected = search_terms(text)
    values = ", ".join("(?, ?)" for _ in selected)
    params: list[str | int] = []
    for term, weight in selected:
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.extend((f"%{escaped}%", weight))
    return values, params


def memory_context(
    conn: sqlite3.Connection, conversation_id: int, text: str,
) -> tuple[str, list[str]]:
    user = conn.execute("SELECT user_id FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
    if user is None:
        return "", []
    user_id = user["user_id"]
    preferences = dict(conn.execute(
        """SELECT kind, body FROM memories WHERE user_id = ? AND status = 'active'
           AND kind IN ('nickname', 'distance')""", (user_id,),
    ).fetchall())
    # JSON escaping can increase the size of free text. Keep the nickname first.
    preference_text = json.dumps(preferences, ensure_ascii=False) if preferences else ""
    if len(preference_text) > 500:
        preferences.pop("distance", None)
        preference_text = json.dumps(preferences, ensure_ascii=False) if preferences else ""
    values, params = search_parameters(text)
    if not params:
        return preference_text, []
    rows = conn.execute(
        rf"""WITH terms(pattern, weight) AS (VALUES {values})
            SELECT m.kind, m.body FROM memories m JOIN terms ON m.body LIKE terms.pattern ESCAPE '\'
            WHERE m.user_id = ? AND m.status = 'active' AND m.kind IN ('agreement', 'memory')
            GROUP BY m.id ORDER BY SUM(terms.weight) DESC, m.updated_at DESC, m.id DESC LIMIT 4""",
        (*params, user_id),
    )
    memories = []
    remaining = 1200
    for kind, body in rows:
        entry = json.dumps({"kind": kind, "body": body}, ensure_ascii=False)
        if len(entry) + 1 <= remaining:
            memories.append(entry)
            remaining -= len(entry) + 1
    return preference_text, memories


@router.get("")
def list_memories(request: Request, admin: Admin) -> list[dict]:
    with connect(request.app.state.database) as conn:
        return [dict(row) for row in conn.execute(
            """SELECT * FROM memories WHERE user_id = ? AND status IN ('active', 'pending')
               ORDER BY updated_at DESC, id DESC""", (admin["user_id"],),
        )]


@router.post("", status_code=201)
def create_memory(body: NewMemory, request: Request, admin: Admin) -> dict:
    user_id = admin["user_id"]
    with connect(request.app.state.database, write=True) as conn:
        if body.source_message_id is not None:
            owned_source(conn, user_id, body.source_message_id)
        return save_memory(conn, user_id, body.kind, body.body, source_message_id=body.source_message_id)


@router.get("/{memory_id}")
def read_memory(memory_id: int, request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database) as conn:
        return dict(owned_memory(conn, admin["user_id"], memory_id))


@router.get("/{memory_id}/source")
def read_source(memory_id: int, request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database) as conn:
        row = owned_memory(conn, admin["user_id"], memory_id)
        if row["source_message_id"] is None:
            raise HTTPException(404, "该条目没有来源消息")
        return dict(owned_source(conn, admin["user_id"], row["source_message_id"]))


@router.post("/{memory_id}/confirm")
def confirm_memory(memory_id: int, request: Request, admin: Admin) -> dict:
    with connect(request.app.state.database, write=True) as conn:
        row = owned_memory(conn, admin["user_id"], memory_id)
        if row["status"] == "active":
            return dict(row)
        invalidate_summaries(conn, admin["user_id"])
        return dict(conn.execute(
            """UPDATE memories SET status = 'active', updated_at = unixepoch()
               WHERE id = ? RETURNING *""", (memory_id,),
        ).fetchone())


@router.patch("/{memory_id}")
def correct_memory(memory_id: int, body: MemoryBody, request: Request, admin: Admin) -> dict:
    user_id = admin["user_id"]
    with connect(request.app.state.database, write=True) as conn:
        row = owned_memory(conn, user_id, memory_id)
        return save_memory(conn, user_id, row["kind"], body.body, status=row["status"],
                           source_message_id=row["source_message_id"], previous=row)


@router.delete("/{memory_id}", status_code=204)
def delete_memory(memory_id: int, request: Request, admin: Admin) -> Response:
    with connect(request.app.state.database, write=True) as conn:
        row = owned_memory(conn, admin["user_id"], memory_id)
        conn.execute("UPDATE memories SET status = 'deleted', updated_at = unixepoch() WHERE id = ?", (memory_id,))
        withdraw_diary_sources(conn, row["source_message_id"])
        invalidate_summaries(conn, admin["user_id"])
    return Response(status_code=204)
