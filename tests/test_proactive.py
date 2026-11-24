import asyncio
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from conftest import add_other_user, conversation, pair
from server import deepseek, proactive
from server.app import create_app
from server.database import connect
from server.event_store import replay
from server.proactive import claim_trigger, finish_trigger, process_proactive
from server.replies import ReplyInput
from test_events import frames

NOW = datetime(2026, 11, 23, 7, tzinfo=UTC)


def settings(target, **overrides):
    return {"enabled": True, "quiet_start": "22:00", "quiet_end": "08:00",
            "daily_limit": 2, "cooldown_minutes": 120, "target_device_id": target} | overrides


def setup_topic(admin, *, target=None, **overrides):
    target = target or admin.get("/api/devices/me").json()["id"]
    assert admin.put("/api/proactive/settings", json=settings(target, **overrides)).status_code == 200
    memory = admin.post("/api/memories", json={"kind": "agreement", "body": "明天一起看星图"}).json()
    return target, memory["id"]


def insert_activity(conn, stamp):
    conn.execute("""INSERT INTO messages(conversation_id, sequence, client_message_id, body, created_at)
                   VALUES (1,1,'user','在吗',?)""", (stamp,))


def test_settings_are_private_and_persist_after_restart(session):
    app, admin, database = session
    one, _ = setup_topic(admin, quiet_start="23:00", quiet_end="06:00")
    two, cookie = add_other_user(database)
    headers = {"Cookie": cookie}
    assert admin.get("/api/proactive/settings", headers=headers).json()["enabled"] is False
    assert admin.put("/api/proactive/settings", headers=headers, json=settings(one)).status_code == 404
    other_settings = settings(two, enabled=False, quiet_start=None, quiet_end=None)
    assert admin.put("/api/proactive/settings", headers=headers, json=other_settings).status_code == 200
    note = admin.post("/api/proactive/notes", json={"body": "试一试便条", "due_in_minutes": 0}).json()
    assert admin.get("/api/proactive/notes", headers=headers).json() == []
    assert admin.delete(f"/api/proactive/notes/{note['id']}", headers=headers).status_code == 404
    restarted = create_app(database, frontend=app.routes[-1].app.directory)
    with TestClient(restarted, cookies=dict(admin.cookies)) as browser:
        assert browser.get("/api/proactive/settings").json() == settings(one, quiet_start="23:00", quiet_end="06:00")
        assert browser.get("/api/proactive/settings", headers=headers).json() == other_settings


@pytest.mark.parametrize("reason", ["disabled", "recent", "quiet", "daily", "cooldown", "offline", "revoked"])
def test_eligibility_blocks_generation(session, reason):
    _, admin, database = session
    target, _ = setup_topic(admin, enabled=reason != "disabled")
    moment = NOW.replace(hour=16, minute=10) if reason == "quiet" else NOW
    with connect(database, write=True) as conn:
        if reason == "recent":
            insert_activity(conn, int(moment.timestamp()) - 5)
        if reason == "revoked":
            conn.execute("UPDATE devices SET revoked_at=unixepoch() WHERE id=?", (target,))
        if reason in ("daily", "cooldown"):
            elapsed = [180, 300] if reason == "daily" else [30]
            conn.executemany(
                "INSERT INTO proactive_runs(user_id,slot,status,published_at) VALUES (1,?,'published',?)",
                [(index, int((moment - timedelta(minutes=minutes)).timestamp()))
                 for index, minutes in enumerate(elapsed)],
            )
        assert claim_trigger(conn, moment, lambda *_: reason != "offline") is None
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE source='proactive'").fetchone()[0] == 0


@pytest.mark.parametrize("change", ["disable", "user", "quiet", "disconnect", "withdraw"])
def test_rechecks_before_publishing(session, change):
    _, admin, database = session
    target, memory = setup_topic(admin)
    moment = NOW.replace(hour=13, minute=59) if change == "quiet" else NOW
    online = True

    def during_generation(_):
        nonlocal moment, online
        if change == "disable":
            assert admin.put("/api/proactive/settings", json=settings(target, enabled=False)).status_code == 200
        if change == "user":
            with connect(database, write=True) as conn:
                insert_activity(conn, int(moment.timestamp()))
        if change == "quiet":
            moment += timedelta(minutes=2)
        if change == "disconnect":
            online = False
        if change == "withdraw":
            assert admin.delete(f"/api/memories/{memory}").status_code == 204
        return "不应写入的候选"

    assert process_proactive(database, during_generation, lambda *_: online, lambda: None, clock=lambda: moment)
    with connect(database) as conn:
        assert conn.execute("SELECT status, published_at FROM proactive_runs").fetchone()[:] == ("blocked", None)
        assert not conn.execute("SELECT 1 FROM messages WHERE source='proactive'").fetchone()


def test_silence_does_not_consume_quota_or_resolve_note(session):
    _, admin, database = session
    setup_topic(admin, daily_limit=1)
    note = admin.post("/api/proactive/notes", json={"body": "到期便条", "due_in_minutes": 0}).json()
    now = datetime.fromtimestamp(note["due_at"], UTC).replace(hour=10) + timedelta(days=1)
    with connect(database, write=True) as conn:
        trigger = claim_trigger(conn, now, lambda *_: True)
        assert trigger.topic.kind == "note"
        assert not finish_trigger(conn, trigger, None, now, lambda *_: True)
        assert claim_trigger(conn, now, lambda *_: True) is None
        later = now + timedelta(minutes=15)
        trigger = claim_trigger(conn, later, lambda *_: True)
        assert trigger.topic.id == note["id"]
        assert finish_trigger(conn, trigger, "今天要继续聊便条吗？", later, lambda *_: True)
        assert not finish_trigger(conn, trigger, "重复", later, lambda *_: True)
    assert admin.get("/api/proactive/notes").json() == []


def test_publication_is_targeted_but_history_shared(session):
    app, admin, database = session
    target, cookie = pair(admin, "目标终端")
    setup_topic(admin, target=target)
    chat = conversation(admin)
    auth = f"priestess_device={admin.cookies.get('priestess_device')}"

    async def run():
        async with frames(app, auth) as control:
            assert not app.state.events.is_online(1, target)
            async with frames(app, cookie) as peer:
                assert app.state.events.is_online(1, target)
                await asyncio.to_thread(process_proactive, database, lambda _: "要继续看星图吗？",
                                        app.state.events.is_online, app.state.events.wake, clock=lambda: NOW)
                assert "event: message.created" in await peer()
                with connect(database, write=True, on_commit=app.state.events.wake) as conn:
                    conn.execute("INSERT INTO events(user_id,conversation_id,kind,payload) VALUES (1,?,'checkpoint','{}')",
                                 (chat,))
                assert "event: checkpoint" in await control()

    admin.portal.call(run)
    [saved] = admin.get(f"/api/conversations/{chat}/history").json()["messages"]
    assert saved["text"] == "要继续看星图吗？" and saved["role"] == "assistant"
    with connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 0


@pytest.mark.parametrize("decision", [{"decision": "silent"}, {"decision": "publish", "text": "要继续看星图吗？"}])
def test_provider_returns_structured_publish_or_silence(session, monkeypatch, decision):
    _, admin, database = session
    setup_topic(admin)
    with connect(database, write=True) as conn:
        trigger = claim_trigger(conn, NOW, lambda *_: True)

    def reply(request, *, timeout):
        body = json.loads(request.data)
        assert body["response_format"] == {"type": "json_object"}
        assert json.loads(body["messages"][-1]["content"])["话题"] == "明天一起看星图"
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(decision)}}]}).encode())

    monkeypatch.setattr(deepseek, "urlopen", reply)
    assert deepseek.DeepSeek("test").generate_proactive(trigger) == decision.get("text")


def test_history_respects_sequence_even_with_interleaved_replies(session):
    _, admin, database = session
    chat = conversation(admin)
    with connect(database, write=True) as conn:
        def insert(sequence, text, role="user", source="web", reply_to=None):
            return conn.execute(
                """INSERT INTO messages(conversation_id,sequence,client_message_id,body,role,source,
                                         reply_to_message_id,status)
                   VALUES (?,?,?,?,?,?,?,'completed')""",
                (chat, sequence, str(sequence), text, role, source, reply_to),
            ).lastrowid

        waiting = insert(1, "另一个旧问题")
        first = insert(2, "第一个问题")
        insert(3, "主动：要看星图吗？", "assistant", "proactive")
        insert(4, "第一个问题的回复", "assistant", reply_to=first)
        current = insert(5, "你刚才说了什么？", source="qq")
        insert(6, "晚到的旧回复", "assistant", reply_to=waiting)
        insert(7, "未来主动搭话", "assistant", "proactive")
        insert(8, "当前请求未来的回复", "assistant", "qq", current)
    result = deepseek.DeepSeek("test").messages(ReplyInput(database, chat, current, "你刚才说了什么？"))
    assert [(item["role"], item["content"]) for item in result[1:]] == [
        ("user", "另一个旧问题"), ("user", "第一个问题"), ("assistant", "【主动搭话】主动：要看星图吗？"),
        ("assistant", "第一个问题的回复"), ("user", "你刚才说了什么？"),
    ]
    # A newer ordinary reply or a future proactive message must not replace the last published original.
    turn = ReplyInput(database, chat, current, "请复述你刚才主动说的话")
    model = deepseek.DeepSeek("test", recent_turns=1)
    for minimal in (True, False):
        prompt = model.messages(turn, minimal=minimal)[0]["content"]
        assert '"主动：要看星图吗？"' in prompt
        assert "未来主动搭话" not in prompt and "第一个问题的回复" not in prompt


def test_publish_once_across_parallel_trigger_restart_and_replay(session):
    app, admin, database = session
    target, cookie = pair(admin, "目标")
    setup_topic(admin, target=target)
    chat = conversation(admin)
    admin_id = admin.get("/api/devices/me").json()["id"]

    def run(_):
        return process_proactive(database, lambda _: "主动消息", lambda *_: True, lambda: None, clock=lambda: NOW)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(run, range(2))) == [False, True]
    restarted = create_app(database, frontend=app.routes[-1].app.directory)
    with TestClient(restarted, cookies=dict(admin.cookies)) as browser:
        assert not run(0)
        url = f"/api/conversations/{chat}/history"
        [message] = browser.get(url).json()["messages"]
        assert message["source"] == "proactive"
        assert browser.get(url, headers={"Cookie": cookie}).json()["messages"] == [message]
        assert replay(database, 1, admin_id, 0) == (None, [])
        control, events = replay(database, 1, target, 0)
        assert control is None and len(events) == 1
        assert json.loads(events[0]["payload"])["message_id"] == message["message_id"]
    with connect(database) as conn:
        assert [conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("messages", "events", "jobs", "deliveries")] == [1, 1, 0, 0]


def test_publication_rolls_back_and_retries_without_regenerating(session, monkeypatch):
    _, admin, database = session
    setup_topic(admin)
    original_finish = proactive.finish_trigger
    commits, generations, wakes = [], [], []

    def fail_first(conn, *args, **kwargs):
        assert [conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("messages", "events")] == [0, 0]
        result = original_finish(conn, *args, **kwargs)
        commits.append(result)
        if len(commits) == 1:
            failure = sqlite3.OperationalError("simulated transient write contention before commit")
            failure.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise failure
        return result

    def generate(trigger):
        generations.append(trigger.id)
        return "一次候选"

    monkeypatch.setattr(proactive, "finish_trigger", fail_first)
    assert process_proactive(database, generate, lambda *_: True, lambda: wakes.append(True), clock=lambda: NOW)
    assert commits == [True, True] and len(generations) == 1 and wakes == [True]
    with connect(database) as conn:
        assert conn.execute("SELECT status FROM proactive_runs").fetchone()[0] == "published"
        assert [conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("messages", "events")] == [1, 1]
