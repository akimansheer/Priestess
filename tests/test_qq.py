import json
from queue import Queue
from threading import Thread

from websockets.sync.server import serve

from server.database import connect
from server.qq import QQSettings
from conftest import pair
from test_channels import issue


def test_onebot_binding_shared_reply_and_reconnect(harness):
    listeners = Queue()
    sends = Queue()
    token = "test-onebot-token"
    bot, friend = "123000", 123001

    def authorize(connection, request):
        if request.headers.get("Authorization") != f"Bearer {token}":
            return connection.respond(401, "Unauthorized")

    def handle(ws):
        for raw in ws:
            request = json.loads(raw)
            action = request["action"]
            if action == "get_login_info":
                data = {"user_id": int(bot)}
            elif action == "get_status":
                data = {"online": True}
            else:
                assert action == "send_private_msg"
                data = {"message_id": 123003}
                sends.put(request["params"])
            ws.send(json.dumps({"status": "ok", "retcode": 0, "data": data, "echo": request["echo"]}))
            if action == "get_status":
                listeners.put(ws)

    def event(ws, message_id, text, **overrides):
        ws.send(json.dumps({
            "post_type": "message", "message_type": "private", "sub_type": "friend",
            "self_id": int(bot), "user_id": friend, "message_id": message_id,
            "message": [{"type": "text", "data": {"text": text}}],
        } | overrides))

    with serve(handle, "127.0.0.1", 0, process_request=authorize) as gateway:
        thread = Thread(target=gateway.serve_forever)
        thread.start()
        try:
            settings = QQSettings(bot, token, f"ws://127.0.0.1:{gateway.socket.getsockname()[1]}")
            with harness(qq=settings) as (_, admin, db):
                target, _ = pair(admin, "书房电脑")
                listener = listeners.get(timeout=5)
                event(listener, 1, f"/绑定 {issue(admin, 'qq')}")
                assert sends.get(timeout=5)["user_id"] == friend
                assert admin.get("/healthz").json()["qq"] == "online"
                [binding] = admin.get("/api/channels/bindings").json()

                listener.close()
                resumed = listeners.get(timeout=6)
                event(resumed, 2, "群聊", message_type="group")
                event(resumed, 3, "机器人自己的消息", user_id=int(bot))
                event(resumed, 4, "共享会话")
                event(resumed, "4", "重投")
                delivery = sends.get(timeout=5)
                assert delivery["user_id"] == friend and delivery["message"][0]["type"] == "text"

                event(resumed, 7, "/出现 书房电脑")
                receipt = sends.get(timeout=5)
                assert receipt["user_id"] == friend
                assert "设备指令已受理" in receipt["message"][0]["data"]["text"]

                assert admin.delete(f"/api/channels/bindings/{binding['id']}").status_code == 204
                event(resumed, 5, "解绑后消息")
                # The next event proves the listener has processed the preceding event.
                event(resumed, 6, f"/绑定 {issue(admin, 'qq')}")
                assert "已绑定" in sends.get(timeout=5)["message"][0]["data"]["text"]
                with connect(db) as conn:
                    rows = conn.execute("SELECT body, source FROM messages WHERE role='user'").fetchall()
                    assert [tuple(row) for row in rows] == [("共享会话", "qq")]
                    assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 1
                    action = conn.execute("SELECT device_id, kind FROM device_actions").fetchone()
                    assert tuple(action) == (target, "show")
        finally:
            gateway.shutdown()
            thread.join(timeout=5)
