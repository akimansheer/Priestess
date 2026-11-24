from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from conftest import conversation, pair
from server.app import create_app
from server.database import MIGRATIONS, connect, migrate
from server.deepseek import DeepSeek, GROWTH_HEADER
from server.diary_store import current_style
from server.replies import ReplyInput


def candidate(conn, user, chat, day, style, source=None, status="pending"):
    job = conn.execute(
        """INSERT INTO background_jobs(user_id,local_date,start_at,end_at,status)
           VALUES (?,?,0,1,'completed')""", (user, f"2026-10-{day:02}",),
    ).lastrowid
    if source is None:
        source = conn.execute(
            """INSERT INTO messages(conversation_id,sequence,client_message_id,body,status)
               VALUES (?,?,?,'原文','completed')""", (chat, job, str(job)),
        ).lastrowid
    conn.execute("INSERT INTO diary_sources VALUES (?,?)", (job, source))
    conn.execute("INSERT INTO diary_entries VALUES (?,?)", (job, "日记"))
    conn.execute("INSERT INTO diary_growth(job_id,body,status) VALUES (?,?,?)", (job, style, status))
    return job, source


def path(job):
    return f"/api/diaries/{job}/growth"


def submission(client, job, action="persona"):
    preview = client.get(path(job)).json()
    return {"action": action, "preview": preview["preview"],
            "evidence": [{"message_id": preview["sources"][0]["id"], "start": 0, "quote": "原文"}]}


def check_prompt(database, chat, expected):
    system = DeepSeek("test").messages(ReplyInput(database, chat, 0, "你好"))[0]["content"]
    if expected:
        assert system.split(GROWTH_HEADER)[1] == expected
    else:
        assert GROWTH_HEADER not in system


def test_activation_order_and_current_only_rollback(session):
    app, admin, db = session
    chat = conversation(admin)
    with connect(db, write=True) as conn:
        a, _ = candidate(conn, 1, chat, 3, "风格A")
        b, _ = candidate(conn, 1, chat, 1, "风格B")
    for job, expected in ((a, "风格A"), (b, "风格B")):
        assert admin.get(path(job)).json()["next_style"] == expected
        assert admin.post(path(job), json=submission(admin, job)).is_success
        check_prompt(db, chat, expected)
    with TestClient(create_app(db, frontend=app.routes[-1].app.directory), cookies=dict(admin.cookies)) as restarted:
        assert restarted.get(path(a)).json()["current_version"] == 2
        check_prompt(db, chat, "风格B")
        assert restarted.post(path(a), json={"action": "rollback"}).status_code == 409
        assert restarted.post(path(b), json={"action": "rollback", "version": 1}).status_code == 409
        for job, expected in ((b, "风格A"), (a, None)):
            assert restarted.post(path(job), json={"action": "rollback"}).is_success
            check_prompt(db, chat, expected)
        with connect(db, write=True) as conn:
            c, _ = candidate(conn, 1, chat, 4, "风格C")
        assert restarted.post(path(c), json=submission(restarted, c)).is_success
        with connect(db) as conn:
            current = current_style(conn, 1)
            assert current["version"] == 3 and current["previous"] is None


@pytest.mark.parametrize("same", [True, False])
def test_simultaneous_admin_approvals(session, same):
    _, admin, db = session
    chat = conversation(admin)
    device, cookie = pair(admin)
    with connect(db, write=True) as conn:
        conn.execute("UPDATE devices SET is_admin=1 WHERE id=?", (device,))
        a, _ = candidate(conn, 1, chat, 1, "A")
        b, _ = candidate(conn, 1, chat, 2, "B")
    barrier = Barrier(2)
    def approve(job, headers):
        data = submission(admin, job)
        barrier.wait(timeout=5)
        return admin.post(path(job), headers=headers, json=data).status_code
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(approve, a, {})
        second = pool.submit(approve, a if same else b, {"Cookie": cookie})
        assert sorted([first.result(), second.result()]) == [200, 409]
    with connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM growth_versions").fetchone()[0] == 1


def test_withdrawal_skips_invalid_ancestor_and_scrubs_all_derivatives(session):
    app, admin, db = session
    chat = conversation(admin)
    with connect(db, write=True) as conn:
        a, _ = candidate(conn, 1, chat, 4, "风格A")
        b, shared = candidate(conn, 1, chat, 2, "风格B")
        extra, _ = candidate(conn, 1, chat, 6, "共同来源版本", shared)
        c, last = candidate(conn, 1, chat, 1, "风格C")
        pending, _ = candidate(conn, 1, chat, 5, "待确认", shared)
        memo, _ = candidate(conn, 1, chat, 3, "衍生记忆", shared)
    for job in (a, b, extra, c, memo):
        assert admin.post(path(job), json=submission(admin, job, "memory" if job == memo else "persona")).is_success
    stale = submission(admin, pending)
    for source, expected in ((shared, "风格C"), (last, "风格A")):
        linked = admin.post("/api/memories", json={"kind": "memory", "body": "关联", "source_message_id": source}).json()
        assert admin.delete(f"/api/memories/{linked['id']}").status_code == 204
        check_prompt(db, chat, expected)
    with TestClient(create_app(db, frontend=app.routes[-1].app.directory), cookies=dict(admin.cookies)) as restarted:
        check_prompt(db, chat, "风格A")
        assert restarted.get(path(a)).json()["current_version"] == 1
        assert restarted.post(path(pending), json=stale).status_code == 404
        for job in (b, extra, c, pending, memo):
            assert restarted.get(path(job)).status_code == 404
        assert restarted.get("/api/memories").json() == []
        with connect(db) as conn:
            assert conn.execute("""SELECT count(*) FROM growth_versions WHERE status='withdrawn'
                                   AND body IS NULL AND job_id IS NULL AND generation IS NULL""").fetchone()[0] == 3
            assert conn.execute("SELECT DISTINCT job_id FROM growth_evidence").fetchall()[0][0] == a
            assert conn.execute("SELECT count(*) FROM growth_evidence").fetchone()[0] == 1


def test_v15_backup_preserves_effective_candidate_and_source(tmp_path):
    original, copy = tmp_path / "old.db", tmp_path / "copy.db"
    with closing(sqlite3.connect(original)) as conn, conn:
        for migration in MIGRATIONS[:15]:
            for statement in migration:
                conn.execute(statement)
        conn.execute("PRAGMA user_version=15")
        for user in (1, 2):
            conn.execute("INSERT INTO users(id) VALUES (?)", (user,))
            conn.execute("INSERT INTO conversations(id,user_id) VALUES (?,?)", (user, user))
            for day in (5, 1):
                candidate(conn, user, user, day, "相同文本", status="persona")
            conn.execute("INSERT INTO memories(user_id,kind,body,status) VALUES (?,'memory','旧记忆','active')", (user,))
            conn.execute("""INSERT INTO channel_bindings(user_id,channel,bot_account_id,sender_ref)
                            VALUES (?,'qq','bot',?)""", (user, str(user)))
        legacy = {user: conn.execute(
            """SELECT g.job_id,g.body FROM diary_growth g JOIN background_jobs j ON j.id=g.job_id
               WHERE g.status='persona' AND j.user_id=? ORDER BY j.local_date DESC LIMIT 1""", (user,),
        ).fetchone() for user in (1, 2)}
    with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(copy)) as target:
        source.backup(target)
    assert migrate(copy) == len(MIGRATIONS)
    with connect(copy) as conn:
        for user, (job, body) in legacy.items():
            active = current_style(conn, user)
            assert tuple(active[key] for key in ("version","previous","job_id","body","date_ordered")) == (
                2, 1, job, body, 1)
            check_prompt(copy, user, body)
            assert conn.execute("SELECT body FROM diary_entries WHERE job_id=?", (job,)).fetchone()[0] == "日记"
            assert conn.execute("SELECT body FROM memories WHERE user_id=? AND status='active'", (user,)).fetchone()[0] == "旧记忆"
            assert conn.execute("SELECT sender_ref FROM channel_bindings WHERE user_id=? AND revoked_at IS NULL", (user,)).fetchone()[0] == str(user)
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
