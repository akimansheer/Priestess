import io
import json
import logging
import sqlite3
import time

import pytest

from conftest import add_other_user, conversation, message
from server import deepseek
from server.channels import accept_event
from server.database import connect, migrate
from server.deepseek import DeepSeek, message_size
from server.memories import memory_context, save_memory
from server.replies import ReplyInput, SHORTEN_INPUT
from server.role_state import dialogue_state
from test_channels import event, issue


def test_memory_search_relevance_and_literal_patterns(session):
    _, admin, database = session
    chat = conversation(admin)
    add_other_user(database)
    with connect(database, write=True) as conn:
        user = conn.execute("SELECT user_id FROM conversations WHERE id=?", (chat,)).fetchone()[0]
        other = conn.execute("SELECT id FROM users WHERE id != ?", (user,)).fetchone()[0]
        save_memory(conn, user, "memory", "博士")
        save_memory(conn, user, "memory", "博士遇到打雷会关窗")
        save_memory(conn, user, "memory", "晚饭吃粥")
        save_memory(conn, user, "memory", "编号 xay，普通文本")
        save_memory(conn, user, "memory", "符号 % _ \\")
        save_memory(conn, user, "memory", "博士的待确认记录", status="pending")
        save_memory(conn, other, "memory", "博士的另一用户私密记录")

        def match(query):
            return [json.loads(item)["body"] for item in memory_context(conn, chat, query)[1]]

        assert match("博士") == ["博士遇到打雷会关窗", "博士"]
        assert match("打雷") == ["博士遇到打雷会关窗"]
        assert match("博士打雷")[0] == "博士遇到打雷会关窗"
        for symbol in ("%", "_", "\\"):
            assert match(symbol) == ["符号 % _ \\"]
        assert match("x_y") == []
        assert match("今天") == []


def seed_history(database, history_width, user_text):
    migrate(database)
    with connect(database, write=True) as conn:
        user = conn.execute("INSERT INTO users DEFAULT VALUES").lastrowid
        chat = conn.execute("INSERT INTO conversations(user_id) VALUES (?)", (user,)).lastrowid
        save_memory(conn, user, "nickname", "星禾")
        save_memory(conn, user, "memory", "打雷" + "低" * 240)
        save_memory(conn, user, "memory", "博士遇到打雷" + "高" * 240)
        for index in range(10):
            mid = conn.execute(
                """INSERT INTO messages (conversation_id, sequence, client_message_id, body, status)
                   VALUES (?, ?, ?, ?, 'completed')""",
                (chat, index * 2 + 1, f"q{index}", f"old-question-{index}-" + "x" * history_width),
            ).lastrowid
            conn.execute(
                """INSERT INTO messages (conversation_id, sequence, client_message_id, body, role, reply_to_message_id)
                   VALUES (?, ?, ?, ?, 'assistant', ?)""",
                (chat, index * 2 + 2, f"a{index}", f"old-answer-{index}-" + "y" * history_width, mid),
            )
        mid = conn.execute(
            "INSERT INTO messages (conversation_id, sequence, client_message_id, body) VALUES (?, 21, 'now', ?)",
            (chat, user_text),
        ).lastrowid
        return ReplyInput(database, chat, mid, user_text)


def test_cropping_removes_summary_then_memories_then_complete_old_turns(tmp_path):
    question = ("博士遇到打雷 🌩️ code() { arr[0] = a_b % 2; }\n" * 210)[:8000]
    turn = seed_history(tmp_path / "context.db", 150, question)
    ample = DeepSeek("test", context_chars=16000, recent_turns=20).messages(turn)
    assert len(ample) == 18  # system, eight complete pairs, current input
    assert "old-question-0" in ample[0]["content"]
    assert "博士遇到打雷高" in ample[0]["content"] and "打雷低" in ample[0]["content"]
    # Keep the same space for optional context after accounting for the mandatory clock/mood.
    with connect(turn.database) as conn:
        limit = 12000 + len(dialogue_state(conn, turn.conversation_id))
    limited = DeepSeek("test", context_chars=limit).messages(turn)
    assert "较早对话摘要" not in limited[0]["content"]
    assert "博士遇到打雷高" in limited[0]["content"]
    assert "打雷低" not in limited[0]["content"]
    assert len(limited) == len(ample)

    tighter = seed_history(tmp_path / "tighter.db", 280, question)
    trimmed = DeepSeek("test", context_chars=limit).messages(tighter)
    assert "相关记忆" not in trimmed[0]["content"]
    assert "较早对话摘要" not in trimmed[0]["content"]
    assert '"nickname": "星禾"' in trimmed[0]["content"]
    assert len(trimmed) < len(limited)
    assert len(trimmed[1:-1]) % 2 == 0
    for q, a in zip(trimmed[1:-1:2], trimmed[2:-1:2], strict=True):
        assert q["content"].split("-")[2] == a["content"].split("-")[2]
    assert "old-question-9" in trimmed[-3]["content"]
    for items, ceiling in ((ample, 16000), (limited, limit), (trimmed, limit)):
        assert message_size(items)[0] <= ceiling
        assert items[-1]["content"] == question


@pytest.mark.parametrize("usage", [{"prompt_tokens": 8123, "completion_tokens": 3}, None])
def test_actual_request_token_reserve_and_usage_log(tmp_path, monkeypatch, caplog, usage):
    turn = seed_history(tmp_path / "tokens.db", 500, "博士 %_\\ 🌩️" * 700)
    captured = []

    def model_call(request, *, timeout):
        captured.append(json.loads(request.data))
        data = {"choices": [{"message": {"content": "已收到。"}}]}
        if usage is not None:
            data["usage"] = usage
        return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(deepseek, "urlopen", model_call)
    model = DeepSeek("test", context_window_tokens=15500)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        assert model(turn) == "已收到。"
    messages = captured[0]["messages"]
    chars, estimate = message_size(messages)
    assert messages[-1]["content"] == turn.text
    assert chars <= model.context_chars
    assert estimate + model.max_tokens + deepseek.TOKEN_MARGIN <= model.context_window_tokens
    assert f"estimated_input_tokens={estimate}" in caplog.text
    assert ("prompt_tokens=8123 completion_tokens=3" if usage else
            "prompt_tokens=unknown completion_tokens=unknown") in caplog.text


def test_oversize_stops_before_provider_and_gives_persistent_web_and_qq_feedback(harness, monkeypatch):
    def unexpected_call(*args, **kwargs):
        pytest.fail("request exceeded local input budget")

    monkeypatch.setattr(deepseek, "urlopen", unexpected_call)
    with harness(DeepSeek("test", context_window_tokens=1400)) as (_, admin, database):
        chat = conversation(admin)
        web = admin.post("/api/messages", json=message(chat, "oversize", "🌩" * 1000)).json()
        assert accept_event(database, event(f"/绑定 {issue(admin)}", "binding")).status == "bound"
        assert accept_event(database, event("🌩" * 1000, "oversize-qq")).status == "accepted"
        for _ in range(80):
            rows = admin.get(f"/api/conversations/{chat}/history").json()["messages"]
            if len(rows) == 3:
                break
            time.sleep(.05)
        assert rows[0]["failure_code"] == rows[1]["failure_code"] == "context_too_long"
        assert rows[0]["text"] == "🌩" * 1000
        assert admin.post(f"/api/messages/{web['message_id']}/retry").json()["detail"] == SHORTEN_INPUT
        with sqlite3.connect(database) as conn:
            assert conn.execute(
                "SELECT m.body FROM deliveries d JOIN messages m ON m.id=d.message_id",
            ).fetchall() == [(SHORTEN_INPUT,)]
