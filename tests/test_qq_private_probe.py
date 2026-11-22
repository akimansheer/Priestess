import json
from threading import Thread

import pytest
from websockets.sync.server import serve

from tools.qq_private_probe import probe, validate_endpoint


@pytest.mark.parametrize("url", [
    "ws://192.0.2.15:3001", "ws://127.0.0.1:3001/?token=query",
    "ws://example.test:3001", "ws://name:password@127.0.0.1:3001",
])
def test_probe_only_accepts_loopback_without_url_credentials(url):
    with pytest.raises(ValueError):
        validate_endpoint(url)


def test_fake_onebot_health_authentication_and_test_contact_reply():
    attempts = []
    sample = {
        "post_type": "message", "message_type": "private", "sub_type": "friend",
        "self_id": 123000, "user_id": 123001, "message_id": 123002,
        "message": [{"type": "text", "data": {"text": "unique challenge"}}],
    }

    def check(connection, request):
        if request.headers.get("Authorization") != "Bearer local-test-secret":
            return connection.respond(401, "Unauthorized")
        return None

    def handler(ws):
        data = {
            "get_login_info": {"user_id": 123000}, "get_status": {"online": True},
            "get_version_info": {"app_version": "mock-1"},
            "get_msg": {"message_id": 123002}, "send_private_msg": {"message_id": 123003},
        }
        for raw in ws:
            request = json.loads(raw)
            name = request["action"]
            attempts.append((name, request["params"]))
            ws.send(json.dumps({"status": "ok", "retcode": 0, "data": data[name], "echo": request["echo"]}))
            if name == "get_version_info":
                for other in (
                    sample | {"user_id": 123004},
                    sample | {"message_type": "group"},
                    sample | {"post_type": "message_sent"},
                    sample | {"message": "different challenge"},
                    sample,
                ):
                    ws.send(json.dumps(other))
            if name == "send_private_msg":
                break

    with serve(handler, "127.0.0.1", 0, process_request=check) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            result = probe(f"ws://127.0.0.1:{server.socket.getsockname()[1]}", "local-test-secret",
                           sender="123001", challenge="unique challenge")
        finally:
            server.shutdown()
            thread.join(timeout=5)
    assert result["wrong_token_rejected"] and result["stable_message_id"] and result["original_private_reply_ack"]
    sends = [params for name, params in attempts if name == "send_private_msg"]
    assert len(sends) == 1 and sends[0]["user_id"] == 123001
