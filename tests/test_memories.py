from contextlib import closing

from fastapi.testclient import TestClient

from conftest import add_other_user, conversation, message, pair
from server.app import create_app
from server.channels import accept_event
from server.database import connect
from server.deepseek import DeepSeek
from server.replies import ReplyInput
from test_channels import event, issue


def system_context(database, chat, message_id=0, text="下一轮"):
    turn = ReplyInput(database, chat, message_id, text)
    return DeepSeek("test-key").messages(turn)[0]["content"]


def test_bound_qq_nickname_applies_to_web_and_survives_restart(session):
    app, admin, database = session
    chat = conversation(admin)
    assert accept_event(database, event(f"/绑定 {issue(admin)}", "bind")).status == "bound"
    assert accept_event(database, event("以后叫我博士。", "first")).status == "accepted"
    assert accept_event(database, event("以后别叫我博士，叫我阿澈吧。", "second")).status == "accepted"
    assert accept_event(database, event("以后叫我不该生效。", "second")).status == "duplicate"
    assert accept_event(database, event("以后叫我外部用户。", "third", sender="unbound")).status == "unbound"
    assert admin.post("/api/messages", json=message(chat, "web-next")).status_code == 202
    with connect(database) as conn:
        web_id = conn.execute("SELECT id FROM messages WHERE client_message_id='web-next'").fetchone()[0]
    assert '"nickname": "阿澈"' in system_context(database, chat, web_id)
    [nickname] = admin.get("/api/memories").json()
    assert nickname["revision"] == 2 and nickname["replaces_id"] is not None
    assert admin.get(f"/api/memories/{nickname['id']}/source").json()["source"] == "qq"

    restarted = create_app(database, frontend=app.routes[-1].app.directory)
    with TestClient(restarted, cookies=dict(admin.cookies)) as after_restart:
        assert after_restart.get("/api/memories").json() == [nickname]
        assert '"nickname": "阿澈"' in system_context(database, chat, web_id)


def test_candidate_confirmation_revision_and_removal(session):
    _, admin, database = session
    chat = conversation(admin)
    assert admin.post("/api/messages", json=message(chat, "capture", "记住：独立验收细节")).status_code == 202
    [candidate] = admin.get("/api/memories").json()
    path = f"/api/memories/{candidate['id']}"
    assert candidate["status"] == "pending"
    next_id = admin.post("/api/messages", json=message(chat, "capture-follow-up")).json()["message_id"]
    next_turn = ReplyInput(database, chat, next_id, "下一轮")
    assert all("独立验收细节" not in row["content"] for row in DeepSeek("test-key").messages(next_turn))
    pending = admin.patch(path, json={"body": "蓝色档案柜"}).json()
    assert pending["status"] == "pending" and pending["source_message_id"] == candidate["source_message_id"]
    assert "蓝色档案柜" not in system_context(database, chat, text="档案柜")
    path = f"/api/memories/{pending['id']}"
    assert admin.post(f"{path}/confirm").json()["status"] == "active"
    assert "蓝色档案柜" in system_context(database, chat, text="档案柜")
    revised = admin.patch(path, json={"body": "红色档案柜"}).json()
    assert revised["replaces_id"] == pending["id"] and revised["revision"] == 3
    assert admin.patch(path, json={"body": "过期写入"}).status_code == 404
    assert "蓝色档案柜" not in system_context(database, chat, text="档案柜")
    assert "红色档案柜" in system_context(database, chat, text="档案柜")
    assert admin.delete(f"/api/memories/{revised['id']}").status_code == 204
    assert admin.get("/api/memories").json() == []
    assert "红色档案柜" not in system_context(database, chat, text="档案柜")


def test_memory_access_and_source_are_user_scoped(session):
    app, admin, database = session
    chat = conversation(admin)
    source = admin.post("/api/messages", json=message(chat, "source", "来源正文")).json()["message_id"]
    saved = admin.post("/api/memories", json={
        "kind": "agreement", "body": "私人约定", "source_message_id": source,
    }).json()
    _, peer = pair(admin)
    _, other = add_other_user(database)
    path = f"/api/memories/{saved['id']}"
    with closing(TestClient(app)) as client:
        assert client.get("/api/memories").status_code == 401
        assert client.get("/api/memories", headers={"Cookie": peer}).status_code == 403
        headers = {"Cookie": other}
        assert client.get("/api/memories", headers=headers).json() == []
        assert client.get(path, headers=headers).status_code == 404
        assert client.get(f"{path}/source", headers=headers).status_code == 404
        assert client.post(f"{path}/confirm", headers=headers).status_code == 404
        assert client.patch(path, headers=headers, json={"body": "different"}).status_code == 404
        assert client.delete(path, headers=headers).status_code == 404
        assert client.post("/api/memories", headers=headers, json={
            "kind": "memory", "body": "外部来源", "source_message_id": source,
        }).status_code == 404
        other_chat = client.post("/api/conversations/default", headers=headers).json()["conversation_id"]
        assert "私人约定" not in system_context(database, other_chat, text="私人约定")
    assert admin.get(f"{path}/source").json()["text"] == "来源正文"
