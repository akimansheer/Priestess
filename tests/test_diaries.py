import json
from datetime import UTC, datetime, timedelta
from threading import Event, Lock
from time import monotonic, sleep

from fastapi.testclient import TestClient

from conftest import add_other_user, conversation, message, pair
from server.app import create_app
from server.database import connect
from server.deepseek import DIARY_HEADER, MEMORY_HEADER, TOKEN_MARGIN, DeepSeek, message_size
from server.diaries import diary_context, process_diary
from server.diary_store import DiaryResult, claim_diary, enqueue_diary, finish_diary, withdraw_diary_sources
from server.memories import memory_context
from server.replies import ReplyInput
from server.role_state import local_datetime
from test_context_budget import seed_history


def wait_until(check):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        if result := check():
            return result
        sleep(.02)
    raise AssertionError("condition did not become true")


def add_sources(database, chat, count):
    now = datetime.now(UTC)
    timezone = "Asia/Shanghai"
    stamp = int((local_datetime(timezone, now).replace(hour=12, minute=0, second=0) - timedelta(days=1)).timestamp())
    with connect(database, write=True) as conn:
        user = conn.execute("SELECT user_id FROM conversations WHERE id=?", (chat,)).fetchone()[0]
        sources = [
            conn.execute(
                """INSERT INTO messages(conversation_id, sequence, client_message_id, body, status, created_at)
                   VALUES (?, ?, ?, ?, 'completed', ?)""", (chat, i, f"source-{i}", f"来源-{i}", stamp),
            ).lastrowid
            for i in range(1, count + 1)
        ]
        job = enqueue_diary(conn, user, timezone, now)
        assert job == enqueue_diary(conn, user, timezone, now)
    return job, sources


def test_frontend_chat_runs_during_diary_and_next_batch_waits(harness):
    entered = {name: Event() for name in ("diary", "web", "diary-second")}
    release_diary, release_web = Event(), Event()
    active = {"diary": 0, "web": 0}
    observed = []
    lock = Lock()

    def record(lane, key, release):
        with lock:
            active[lane] += 1
            observed.append(tuple(active.values()))
            entered[key].set()
        try:
            if release is not None:
                assert release.wait(5)
        finally:
            with lock:
                active[lane] -= 1

    def write(batch):
        record("diary", "diary-second" if batch.draft else "diary", None if batch.draft else release_diary)
        return DiaryResult("阶段摘录")

    def reply(_):
        record("web", "web", release_web)
        return "前台回复"

    with harness(reply, generate_diary=write) as (_, admin, database):
        chat = conversation(admin)
        job, _ = add_sources(database, chat, 7)
        try:
            assert entered["diary"].wait(5)
            assert admin.post("/api/messages", json=message(chat, "concurrent")).status_code == 202
            assert entered["web"].wait(5)
            assert (1, 1) in observed
            release_diary.set()
            wait_until(lambda: admin.get("/api/diaries").json()[0]["status"] == "pending")
            assert not entered["diary-second"].wait(1.2)
        finally:
            release_diary.set()
            release_web.set()
        assert entered["diary-second"].wait(5)
        wait_until(lambda: admin.get("/api/diaries").json()[0]["status"] == "completed")
        assert all(background <= 1 and chat <= 1 and background + chat <= 2 for background, chat in observed)
        assert admin.get("/api/diaries").json()[0]["id"] == job


def test_restarts_resume_checkpoint_and_reject_old_attempt(session):
    app, admin, database = session
    chat = conversation(admin)
    job, sources = add_sources(database, chat, 8)
    assert process_diary(database, lambda batch: DiaryResult("第一段"))
    with connect(database, write=True) as conn:
        interrupted = claim_diary(conn)
        assert interrupted.draft == "第一段"
    seen = []

    def generate(batch):
        seen.append(batch)
        return DiaryResult("完成的摘录")

    restarted = create_app(database, generate_diary=generate, frontend=app.routes[-1].app.directory)
    with TestClient(restarted, cookies=dict(admin.cookies)) as browser:
        wait_until(lambda: browser.get("/api/diaries").json()[0]["status"] == "completed")
        assert browser.post("/api/diaries/queue").json() == {"job_id": job}
    assert len(seen) == 1 and seen[0].draft == "第一段" and seen[0].attempt > interrupted.attempt
    assert [source[0] for source in seen[0].sources] == sources[5:]
    with connect(database, write=True) as conn:
        assert not finish_diary(conn, interrupted, DiaryResult("过期回复"))
        assert conn.execute("SELECT COUNT(*) FROM diary_entries").fetchone()[0] == 1
        assert [row[0] for row in conn.execute("SELECT message_id FROM diary_sources ORDER BY message_id")] == sources


def test_day_bounds_use_user_timezone(session):
    _, admin, database = session
    chat = conversation(admin)
    _, other_cookie = add_other_user(database)
    other = admin.post("/api/conversations/default", headers={"Cookie": other_cookie}).json()["conversation_id"]
    moment = datetime(2026, 11, 24, 1, tzinfo=UTC)
    stamp = int(datetime(2026, 11, 23, 3, tzinfo=UTC).timestamp())
    with connect(database, write=True) as conn:
        for cid in (chat, other):
            user_id = conn.execute("SELECT user_id FROM conversations WHERE id=?", (cid,)).fetchone()[0]
            timezone = "Asia/Shanghai" if cid == chat else "America/New_York"
            conn.execute("UPDATE users SET timezone=? WHERE id=?", (timezone, user_id))
            conn.execute("""INSERT INTO messages(conversation_id, sequence, client_message_id, body, status, created_at)
                            VALUES (?, 1, 'seed', 'input', 'completed', ?)""", (cid, stamp))
            enqueue_diary(conn, user_id, timezone, moment)
        assert [row[0] for row in conn.execute("SELECT local_date FROM background_jobs ORDER BY user_id")] == [
            "2026-11-23", "2026-11-22",
        ]


def test_withdrawal_and_growth_approval_rollback(session):
    _, admin, database = session
    chat = conversation(admin)
    job, sources = add_sources(database, chat, 2)
    memo = admin.post("/api/memories", json={
        "kind": "memory", "body": "关联记忆", "source_message_id": sources[0],
    }).json()
    with connect(database, write=True) as conn:
        stale = claim_diary(conn)
    assert admin.patch(f"/api/memories/{memo['id']}", json={"body": "替换记忆"}).status_code == 200
    with connect(database, write=True) as conn:
        assert not finish_diary(conn, stale, DiaryResult("旧日记"))
        assert not conn.execute("SELECT 1 FROM diary_entries").fetchone()
        active = claim_diary(conn)
        assert [source[0] for source in active.sources] == sources[1:]
        assert finish_diary(conn, active, DiaryResult("主题：打雷时关窗", "用简洁风格解释问题",
                                                    ((sources[1], "来源-2"),)))
    turn = ReplyInput(database, chat, 0, "下一轮")
    model = DeepSeek("test")
    assert "简洁风格" not in model.messages(turn)[0]["content"]
    path = f"/api/diaries/{job}/growth"
    _, other = add_other_user(database)
    assert admin.get("/api/diaries", headers={"Cookie": other}).json() == []
    assert admin.post(path, headers={"Cookie": other}, json={"action": "persona"}).status_code == 404
    preview = admin.get(path).json()
    assert preview["evidence"] == [{"message_id": sources[1], "start": 0, "quote": "来源-2"}]
    assert admin.post(path, json={"action": "persona", "preview": preview["preview"],
                                 "evidence": preview["evidence"]}).json()["status"] == "persona"
    assert "简洁风格" in model.messages(turn)[0]["content"]
    assert admin.post(path, json={"action": "rollback"}).json()["status"] == "rolled_back"
    assert "简洁风格" not in model.messages(turn)[0]["content"]
    next_memory = admin.post("/api/memories", json={
        "kind": "memory", "body": "剩余来源说明", "source_message_id": sources[1],
    }).json()
    assert admin.delete(f"/api/memories/{next_memory['id']}").status_code == 204
    assert admin.get("/api/diaries").json()[0]["body"] is None
    with connect(database) as conn:
        assert diary_context(conn, chat, "回顾打雷", 0) == []


def test_growth_can_be_confirmed_as_memory_and_withdrawn_with_its_source(session):
    _, admin, database = session
    chat = conversation(admin)
    job, sources = add_sources(database, chat, 1)
    with connect(database, write=True) as conn:
        batch = claim_diary(conn)
        assert finish_diary(conn, batch, DiaryResult("日记", "优先使用简洁示例"))
    path = f"/api/diaries/{job}/growth"
    preview = admin.get(path).json()
    assert preview["evidence"] == []
    assert admin.post(path, json={"action": "memory", "preview": preview["preview"],
                                 "evidence": [{"message_id": sources[0], "start": 0, "quote": "来源-1"}]}
                      ).json()["status"] == "memory"
    assert admin.post(path, json={"action": "memory"}).status_code == 409
    [promoted] = admin.get("/api/memories").json()
    assert promoted["body"] == "优先使用简洁示例" and promoted["status"] == "active"
    assert admin.patch(f"/api/memories/{promoted['id']}", json={"body": "使用短示例"}).status_code == 200
    linked = admin.post("/api/memories", json={
        "kind": "memory", "body": "来源关联", "source_message_id": sources[0],
    }).json()
    assert admin.delete(f"/api/memories/{linked['id']}").status_code == 204
    assert admin.get("/api/memories").json() == []


def test_topic_recall_and_diary_trim_first(tmp_path):
    turn = seed_history(tmp_path / "context.db", 125, "请回顾博士遇到打雷")
    with connect(turn.database, write=True) as conn:
        user = conn.execute("SELECT user_id FROM conversations WHERE id=?", (turn.conversation_id,)).fetchone()[0]
        for day in range(1, 4):
            j = conn.execute(
                "INSERT INTO background_jobs(user_id, local_date, start_at, end_at, status) VALUES (?, ?, 0, 1, 'completed')",
                (user, f"2026-11-0{day}"),
            ).lastrowid
            conn.execute("INSERT INTO diary_entries VALUES (?, ?)", (j, "普通段落" * 90 + "博士遇到打雷关窗"))
        _, memories = memory_context(conn, turn.conversation_id, turn.text)
        memory_chars = sum(len(item) + 1 for item in memories)
        diary = diary_context(conn, turn.conversation_id, turn.text, memory_chars)
        assert len(diary) == 2
        diary_chars = sum(len(item) + 1 for item in diary)
        assert diary_chars <= 600 and diary_chars + memory_chars <= 1200
        assert all("打雷" in json.loads(item)["摘录"] for item in diary)
        assert diary_context(conn, turn.conversation_id, "博士遇到打雷", 0) == []
        assert len(diary_context(conn, turn.conversation_id, "回顾2026-11-01日记", 0)) == 1
    model = DeepSeek("test")
    full = model.messages(turn)
    system = full[0]["content"]
    assert DIARY_HEADER in system and MEMORY_HEADER in system and "较早对话摘要" in system
    before, after = system.split(DIARY_HEADER, 1)
    summary = after[after.index("\n\n较早对话摘要"):]
    base, memory = before.split(MEMORY_HEADER, 1)
    for content, history in (
        (before + summary, full[1:]),
        (before, full[1:]),
        (base + MEMORY_HEADER + memory.splitlines()[0], full[1:]),
        (base, full[1:]),
        (base, full[3:]),
    ):
        expected = [{"role": "system", "content": content}, *history]
        window = message_size(expected)[1] + model.max_tokens + TOKEN_MARGIN
        assert DeepSeek("test", context_window_tokens=window).messages(turn) == expected


def test_evidence_boundaries_permissions_and_model_citations(session, monkeypatch):
    _, admin, database = session
    job, ids = add_sources(database, conversation(admin), 3)
    path = f"/api/diaries/{job}/growth"
    long = "🌙" * 160
    original = "甲\r\n" + long + "乙"
    with connect(database, write=True) as conn:
        conn.execute("UPDATE messages SET body=? WHERE id=?", (original, ids[0]))
        batch = claim_diary(conn)
        def complete(self, messages, *args, **kwargs):
            assert json.loads(messages[1]["content"])["新对话"][0] == {"message_id": ids[0], "text": original}
            return json.dumps({"diary": "日记", "growth": "简短一些", "evidence": [
                {"message_id": ids[0], "quote": long}, {"message_id": ids[1], "quote": "编写的示例"},
                {"message_id": ids[2] + 1, "quote": "来源-3"},
            ]})
        model = DeepSeek("test")
        monkeypatch.setattr(DeepSeek, "complete", complete)
        assert finish_diary(conn, batch, model.generate_diary(batch))
    preview = admin.get(path).json()
    first = {"message_id": ids[0], "start": 3, "quote": long}
    assert preview["evidence"] == [first]
    valid = [first, {"message_id": ids[1], "start": 0, "quote": "来源-2"},
             {"message_id": ids[2], "start": 0, "quote": "来源-3"}]
    payload = {"action": "persona", "preview": preview["preview"], "evidence": valid}
    _, peer = pair(admin)
    paired = admin.get(path, headers={"Cookie": peer}).json()
    assert paired["evidence"] == [first] and paired["sources"] == []
    assert admin.post(path, headers={"Cookie": peer}, json=payload).status_code == 403
    _, other = add_other_user(database)
    assert admin.get(path, headers={"Cookie": other}).status_code == 404
    assert admin.post(path, headers={"Cookie": other}, json=payload).status_code == 404
    other_chat = admin.post("/api/conversations/default", headers={"Cookie": other}).json()["conversation_id"]
    _, foreign_ids = add_sources(database, other_chat, 1)
    foreign_ref = {"message_id": foreign_ids[0], "start": 0, "quote": "来源-1"}
    assert admin.post(path, json=dict(payload, evidence=[foreign_ref])).status_code == 422
    assert admin.post(path, json={"action": "persona"}).status_code == 409
    for invalid in ([], valid + [first], [dict(first, quote=long+"乙")], [dict(first, quote="…")],
                    [dict(first, quote=long[:32]+"来源-2")], [dict(first, message_id=ids[-1]+1)],
                    [dict(first, start=0, quote="甲\n")], [dict(first, start=9999)]):
        assert admin.post(path, json=dict(payload, evidence=invalid)).status_code == 422
    assert admin.get(path).json() == preview
    assert admin.post(path, json=payload).status_code == 200
    assert admin.get(path).json()["evidence"] == valid


def test_preview_rejects_style_change_and_same_job_regeneration(session):
    _, admin, database = session
    chat = conversation(admin)
    job, ids = add_sources(database, chat, 2)
    path = f"/api/diaries/{job}/growth"
    result = DiaryResult("日记", "保持简短", ((ids[1], "来源-2"),))
    with connect(database, write=True) as conn:
        assert finish_diary(conn, claim_diary(conn), result)
        user = conn.execute("SELECT user_id FROM conversations WHERE id=?", (chat,)).fetchone()[0]
        another = conn.execute(
            "INSERT INTO background_jobs(user_id, local_date, start_at, end_at, status) VALUES (?, '2020-01-01', 0, 1, 'completed')",
            (user,),
        ).lastrowid
        conn.execute("INSERT INTO diary_growth(job_id,body) VALUES (?, '另一风格')", (another,))
        conn.execute("INSERT INTO diary_sources VALUES (?, ?)", (another, ids[1]))
    def submission(endpoint, action):
        preview = admin.get(endpoint).json()
        return {"action": action, "preview": preview["preview"],
                "evidence": [{"message_id": ids[1], "start": 0, "quote": "来源-2"}]}
    stale = submission(path, "memory")
    second = f"/api/diaries/{another}/growth"
    assert admin.post(second, json=submission(second, "persona")).status_code == 200
    assert admin.post(second, json={"action": "rollback"}).status_code == 200
    assert admin.post(path, json=stale).status_code == 409
    stale = submission(path, "memory")
    linked = admin.post("/api/memories", json={"kind": "memory", "body": "来源", "source_message_id": ids[0]}).json()
    assert admin.delete(f"/api/memories/{linked['id']}").status_code == 204
    assert admin.post(path, json=stale).status_code == 404
    with connect(database, write=True) as conn:
        assert finish_diary(conn, claim_diary(conn), result)
    assert admin.get(path).json()["candidate"] == result.growth
    assert admin.post(path, json=stale).status_code == 409
    # Repeat with identical eligible sources, quotes and text. Only the generation changes.
    stale = submission(path, "memory")
    with connect(database, write=True) as conn:
        withdraw_diary_sources(conn, ids[1])
        assert finish_diary(conn, claim_diary(conn), result)
    assert admin.post(path, json=stale).status_code == 409
    assert admin.get("/api/memories").json() == []
