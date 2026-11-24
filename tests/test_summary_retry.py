import io
import json
import logging
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from urllib.error import HTTPError

import pytest

from conftest import conversation, message
from server import deepseek, role_state
from server.channels import accept_event
from server.database import connect
from server.deepseek import DeepSeek
from server.memories import save_memory
from server.replies import claim, finish, process_next
from server.summaries import build_summary, invalidate_summaries, publish_summary
from test_channels import event, issue
from test_context_budget import seed_history


def rejection(request, *, context=True):
    detail = {"error": {"message": "This model's maximum context length is exceeded."
                        if context else "Invalid format"}}
    return HTTPError(request.full_url, 400, "Bad Request", None, io.BytesIO(json.dumps(detail).encode()))


def success():
    return io.BytesIO(b'{"choices":[{"message":{"content":"OK"}}]}')


@pytest.mark.parametrize("mutation", ["correct", "delete"])
def test_summary_sources_and_late_publish_after_memory_change(tmp_path, mutation):
    turn = seed_history(tmp_path / "summary.db", 100, "接着说")
    model = DeepSeek("test")
    assert "old-question-0" in model.messages(turn)[0]["content"]
    with connect(turn.database, write=True) as conn:
        user = conn.execute("SELECT user_id FROM conversations WHERE id=?", (turn.conversation_id,)).fetchone()[0]
        source = conn.execute("SELECT id FROM messages WHERE client_message_id='q0'").fetchone()[0]
        entry = save_memory(conn, user, "agreement", "原约定", source_message_id=source)
    assert "old-question-0" in model.messages(turn)[0]["content"]
    with connect(turn.database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM summary_sources").fetchone()[0] == 2
        draft = build_summary(conn, turn.conversation_id, 5)
        assert draft and source in draft.source_ids
    with connect(turn.database, write=True) as conn:
        if mutation == "correct":
            previous = conn.execute("SELECT * FROM memories WHERE id=?", (entry["id"],)).fetchone()
            save_memory(conn, user, "agreement", "新约定", previous=previous, source_message_id=source)
        else:
            conn.execute("UPDATE memories SET status='deleted' WHERE id=?", (entry["id"],))
            invalidate_summaries(conn, user)
        assert conn.execute("SELECT COUNT(*) FROM conversation_summaries").fetchone()[0] == 0
        assert not publish_summary(conn, draft)
    context = model.messages(turn)[0]["content"]
    assert "old-question-1" in context and "old-question-0" not in context


def test_summary_failure_leaves_web_and_bound_qq_chat_working(harness, monkeypatch):
    def broken(*args):
        raise RuntimeError("summary rebuild failed")

    monkeypatch.setattr(deepseek, "refresh_summary", broken)
    captured = []
    def capture(request, **kwargs):
        captured.append(json.loads(request.data)["messages"][0]["content"])
        return success()
    monkeypatch.setattr(deepseek, "urlopen", capture)
    monkeypatch.setattr(role_state, "utc_now", lambda: datetime(2026, 11, 23, 16, 1, tzinfo=UTC))
    with harness(DeepSeek("test")) as (_, admin, database):
        chat = conversation(admin)
        assert admin.put("/api/role-state", json=dict(mood="tired", timezone="Asia/Shanghai",
                                                       rest_start="23:00", rest_end="07:00")).is_success
        state = admin.get(f"/api/conversations/{chat}/history").json()["role_state"]
        assert (state["local_time"], state["mood"], state["resting"]) == ("00:01", "tired", True)
        with connect(database, write=True) as conn:
            for i in range(1, 11):
                conn.execute(
                    """INSERT INTO messages (conversation_id, sequence, client_message_id, body, status)
                       VALUES (?, ?, ?, 'older turn', 'completed')""",
                    (chat, i, f"seed-{i}"),
                )
        assert admin.post("/api/messages", json=message(chat, "web-next")).status_code == 202
        assert accept_event(database, event(f"/绑定 {issue(admin)}", "bind")).status == "bound"
        assert accept_event(database, event("QQ next", "qq-next")).status == "accepted"
        for _ in range(60):
            with connect(database) as conn:
                replies = [tuple(row) for row in conn.execute(
                    "SELECT source, body FROM messages WHERE role='assistant' ORDER BY sequence",
                )]
            if len(replies) == 2:
                break
            sleep(.05)
        assert replies == [("web", "OK"), ("qq", "OK")]
        assert len(captured) == 2
        assert all("2026-11-24 00:01（Asia/Shanghai），休息中。语气疲倦" in text for text in captured)


@pytest.mark.parametrize(("mode", "calls", "status"), [
    ("success", 2, "completed"), ("both-reject", 2, "failed"),
    ("other-error", 1, "failed"), ("expired", 1, "failed"),
])
def test_provider_retry_shares_job_and_remaining_deadline(tmp_path, monkeypatch, caplog, mode, calls, status):
    turn = seed_history(tmp_path / "retry.db", 80, "完整输入")
    with connect(turn.database, write=True) as conn:
        job_id = conn.execute("INSERT INTO jobs(message_id) VALUES (?)", (turn.message_id,)).lastrowid
    clock = [10.0]
    requests = []
    monkeypatch.setattr(deepseek, "monotonic", lambda: clock[0])

    def upstream(request, *, timeout):
        requests.append((json.loads(request.data), timeout))
        if len(requests) == 1:
            clock[0] += 30 if mode == "expired" else 27
            raise rejection(request, context=mode != "other-error")
        if mode == "both-reject":
            raise rejection(request)
        return success()

    monkeypatch.setattr(deepseek, "urlopen", upstream)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        assert process_next(turn.database, DeepSeek("test"), 60)
    assert len(requests) == calls
    assert requests[0][1] == 30
    if calls == 2:
        first, second = (request["messages"] for request, _ in requests)
        assert len(second) == 2 and len(second) < len(first)
        assert second[-1] == first[-1] == {"role": "user", "content": turn.text}
        assert '"nickname": "星禾"' in second[0]["content"]
        assert all("当地时间" in request[0]["content"] and "语气平静" in request[0]["content"]
                   for request in (first, second))
        assert requests[1][1] == 3
    assert f"model_request job_id={job_id} message_id={turn.message_id} attempt={calls}" in caplog.text
    with connect(turn.database) as conn:
        assert tuple(conn.execute("SELECT status, attempts FROM jobs WHERE id=?", (job_id,)).fetchone()) == (status, 1)
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE reply_to_message_id=?",
                            (turn.message_id,)).fetchone()[0] == int(status == "completed")


def test_slow_chunked_response_cannot_extend_deadline(tmp_path, monkeypatch):
    class Trickle(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for _ in range(35):
                    self.wfile.write(b"1\r\n \r\n")
                    self.wfile.flush()
                    sleep(.04)
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Trickle) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setattr(deepseek, "ENDPOINT", f"http://127.0.0.1:{server.server_port}/")
            turn = seed_history(tmp_path / "slow.db", 40, "check")
            model = DeepSeek("test")
            messages = model.messages(turn)
            start = monotonic()
            with pytest.raises(TimeoutError):
                model.request(turn, messages, start + .3, 1)
            assert monotonic() - start < .9
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("reclaim", [False, True])
def test_completion_lease_guard_accepts_only_current_attempt(tmp_path, reclaim):
    turn = seed_history(tmp_path / "lease.db", 20, "当前请求")
    with connect(turn.database, write=True) as conn:
        conn.execute("INSERT INTO jobs(message_id) VALUES (?)", (turn.message_id,))
    first = claim(turn.database, 60)
    with connect(turn.database, write=True) as conn:
        conn.execute("UPDATE jobs SET lease_expires_at = unixepoch() - 1")
    second = claim(turn.database, 60) if reclaim else None
    finish(turn.database, first, "first")
    if second is not None:
        finish(turn.database, second, "second")
    with connect(turn.database) as conn:
        bodies = [row["body"] for row in conn.execute(
            "SELECT body FROM messages WHERE reply_to_message_id=?", (turn.message_id,),
        )]
    assert bodies == ["second" if reclaim else "first"]
