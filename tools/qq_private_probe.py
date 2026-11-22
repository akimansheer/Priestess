"""M2-04: verify an existing OneBot 11 loopback service with an owned test contact."""

import argparse
import json
import os
import secrets
from ipaddress import ip_address
from time import monotonic
from urllib.parse import urlsplit

from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import connect

REPLY = "Priestess M2-04 私聊验收回执"


def validate_endpoint(url):
    endpoint = urlsplit(url)
    if (
        endpoint.scheme != "ws" or endpoint.hostname is None or endpoint.username is not None
        or endpoint.query or endpoint.fragment or not ip_address(endpoint.hostname).is_loopback
    ):
        raise ValueError("Use a loopback ws:// URL without credentials, query or fragment.")


def socket(url, token):
    return connect(url, additional_headers={"Authorization": f"Bearer {token}"},
                   proxy=None, open_timeout=5, max_size=1024 * 1024)


def packets(ws, seconds):
    deadline = monotonic() + seconds
    while (remaining := deadline - monotonic()) > 0:
        packet = json.loads(ws.recv(timeout=remaining))
        if isinstance(packet, dict):
            yield packet
    raise TimeoutError


def action(ws, name, params=None):
    echo = secrets.token_hex(8)
    ws.send(json.dumps({"action": name, "params": params or {}, "echo": echo}))
    for packet in packets(ws, 5):
        if packet.get("echo") == echo:
            if packet.get("status") != "ok" or packet.get("retcode") != 0:
                raise RuntimeError(f"OneBot rejected {name}.")
            data = packet.get("data")
            if not isinstance(data, dict):
                raise RuntimeError(f"OneBot returned invalid {name} data.")
            return data


def validate_wrong_token(url):
    try:
        with socket(url, secrets.token_urlsafe(32)) as ws:
            action(ws, "get_login_info")
    except InvalidStatus as exc:
        if exc.response.status_code not in (401, 403):
            raise
        return
    except ConnectionClosed as exc:
        if exc.rcvd is None or exc.rcvd.code not in (1008, 4001, 4003, 4401, 4403):
            raise
        return
    raise RuntimeError("The endpoint accepted an incorrect token.")


def text_only(message):
    if isinstance(message, str):
        return message
    if isinstance(message, list) and all(
        isinstance(part, dict) and part.get("type") == "text"
        and isinstance(part.get("data"), dict) and isinstance(part["data"].get("text"), str)
        for part in message
    ):
        return "".join(part["data"]["text"] for part in message)
    return None


def matches(packet, own_id, sender, challenge):
    return (
        packet.get("post_type") == "message" and packet.get("message_type") == "private"
        and packet.get("sub_type") == "friend" and str(packet.get("self_id")) == own_id
        and str(packet.get("user_id")) == sender and sender != own_id
        and text_only(packet.get("message")) == challenge
        and isinstance(packet.get("message_id"), (int, str))
        and str(packet["message_id"]).lstrip("-").isdigit()
    )


def probe(url, token, *, sender=None, challenge=None, seconds=45):
    validate_endpoint(url)
    if (sender is None) != (challenge is None):
        raise ValueError("Provide both the test account and the unique challenge to enable one reply.")
    with socket(url, token) as ws:
        account = action(ws, "get_login_info")
        status = action(ws, "get_status")
        version = action(ws, "get_version_info")
        own_id = str(account.get("user_id"))
        if not own_id.isdigit() or status.get("online") is not True:
            raise RuntimeError("OneBot is reachable, but the QQ account is not confirmed online.")
        validate_wrong_token(url)
        safe_version = str(version.get("app_version", "unknown"))
        if not all(c.isalnum() or c in ".-+" for c in safe_version) or len(safe_version) > 64:
            safe_version = "unrecognized"
        result = {"online": True, "wrong_token_rejected": True, "version": safe_version}
        if sender is None:
            return result
        if not sender.isascii() or not sender.isdecimal() or sender == own_id or not challenge.strip():
            raise ValueError("Choose a different owned test account and a nonempty challenge.")
        print("Waiting for the exact challenge from the owned test account.", flush=True)
        for incoming in packets(ws, seconds):
            if not matches(incoming, own_id, sender, challenge):
                continue
            found = action(ws, "get_msg", {"message_id": incoming["message_id"]})
            if str(found.get("message_id")) != str(incoming["message_id"]):
                raise RuntimeError("The received message ID did not resolve to the same message.")
            sent = action(ws, "send_private_msg", {
                "user_id": int(sender), "message": [{"type": "text", "data": {"text": REPLY}}],
            })
            if sent.get("message_id") is None:
                raise RuntimeError("The send response did not provide a message ID.")
            result.update(private_event="friend", stable_message_id=True, original_private_reply_ack=True)
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="ws://127.0.0.1:3001")
    parser.add_argument("--sender", help="QQ number of your separate test account")
    parser.add_argument("--challenge", help="Unique exact text you will send from the test account")
    args = parser.parse_args()
    token = os.environ.get("PRIESTESS_ONEBOT_TOKEN", "").strip()
    if not token:
        parser.error("Set PRIESTESS_ONEBOT_TOKEN in this process.")
    try:
        print(json.dumps(probe(args.url, token, sender=args.sender, challenge=args.challenge)))
    except (ValueError, RuntimeError, TimeoutError, OSError, WebSocketException) as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        parser.exit(1, f"QQ probe failed: {reason}\n")


if __name__ == "__main__":
    main()
