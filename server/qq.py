import json
import logging
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from ipaddress import ip_address
from pathlib import Path
from threading import Event
from time import monotonic
from urllib.parse import urlsplit

from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection, connect

from .channels import ChannelEvent, accept_event
from .deliveries import Delivery, RejectedDelivery, RetryableDelivery

logger = logging.getLogger("uvicorn.error")
REQUEST_TIMEOUT = 5


def numeric_id(value: object, *, signed: bool = False) -> str | None:
    if type(value) not in (int, str):
        return None
    text = str(value)
    digits = text.removeprefix("-") if signed else text
    if not (1 <= len(digits) <= 20 and digits.isascii() and digits.isdecimal()):
        return None
    return str(int(text))


@dataclass(frozen=True)
class QQSettings:
    bot_account_id: str
    token: str = field(repr=False)
    url: str = "ws://127.0.0.1:3001"

    def __post_init__(self) -> None:
        endpoint = urlsplit(self.url)
        if (
            endpoint.scheme != "ws" or not endpoint.hostname or endpoint.username is not None
            or endpoint.query or endpoint.fragment or not ip_address(endpoint.hostname).is_loopback
            or not endpoint.port
        ):
            raise ValueError("QQ requires a loopback ws:// URL with an explicit port and no credentials.")
        if not self.bot_account_id or numeric_id(self.bot_account_id) != self.bot_account_id or self.bot_account_id == "0":
            raise ValueError("qq.bot_account_id must be the configured QQ account as a decimal string.")
        if not self.token or not self.token.isascii() or any(not 33 <= ord(c) <= 126 for c in self.token):
            raise ValueError("Set PRIESTESS_ONEBOT_TOKEN to the local OneBot access token.")


def private_text(packet: dict, bot: str) -> ChannelEvent | None:
    if (
        packet.get("post_type") != "message" or packet.get("message_type") != "private"
        or packet.get("sub_type") != "friend" or numeric_id(packet.get("self_id")) != bot
    ):
        return None
    sender = numeric_id(packet.get("user_id"))
    message_id = numeric_id(packet.get("message_id"), signed=True)
    if sender in (None, "0", bot) or message_id is None:
        return None
    message = packet.get("message")
    if isinstance(message, list) and all(
        isinstance(segment, dict) and segment.get("type") == "text"
        and isinstance(segment.get("data"), dict) and isinstance(segment["data"].get("text"), str)
        for segment in message
    ):
        message = "".join(segment["data"]["text"] for segment in message)
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= 8000:
        return None
    return ChannelEvent(
        channel="qq", bot_account_id=bot, sender_ref=sender, conversation_ref=sender,
        external_message_id=message_id, text=message, is_private=True, is_self=False,
    )


def read_packet(ws: ClientConnection, timeout: float) -> dict:
    try:
        packet = json.loads(ws.recv(timeout=timeout))
    except (ValueError, UnicodeError):
        return {}
    return packet if isinstance(packet, dict) else {}


class OneBotError(Exception):
    def __init__(self, retcode: object = None):
        self.retcode = retcode


def call(ws: ClientConnection, action: str, **params: object) -> dict:
    echo = secrets.token_hex(8)
    ws.send(json.dumps({"action": action, "params": params, "echo": echo}))
    deadline = monotonic() + REQUEST_TIMEOUT
    while (remaining := deadline - monotonic()) > 0:
        packet = read_packet(ws, remaining)
        if packet.get("echo") != echo:
            continue
        if packet.get("status") != "ok" or packet.get("retcode") != 0:
            raise OneBotError(packet.get("retcode"))
        data = packet.get("data")
        if isinstance(data, dict):
            return data
        raise OneBotError()
    raise TimeoutError


class QQAdapter:
    def __init__(self, settings: QQSettings):
        self.settings = settings
        self.ready = Event()

    def socket(self) -> ClientConnection:
        return connect(
            self.settings.url, additional_headers={"Authorization": f"Bearer {self.settings.token}"},
            proxy=None, open_timeout=REQUEST_TIMEOUT, close_timeout=1, max_size=1024 * 1024,
        )

    def verify_account(self, ws: ClientConnection) -> None:
        if numeric_id(call(ws, "get_login_info").get("user_id")) != self.settings.bot_account_id:
            raise OneBotError()

    def send(self, delivery: Delivery) -> str:
        if delivery.channel != "qq" or delivery.bot_account_id != self.settings.bot_account_id:
            raise RejectedDelivery
        return self.send_text(delivery.conversation_ref, delivery.text)

    def send_text(self, recipient: str, text: str) -> str:
        if numeric_id(recipient) != recipient or recipient in ("0", self.settings.bot_account_id):
            raise RejectedDelivery
        attempted = False
        try:
            with self.socket() as ws:
                self.verify_account(ws)
                attempted = True
                result = call(ws, "send_private_msg", user_id=int(recipient),
                              message=[{"type": "text", "data": {"text": text}}])
                return numeric_id(result.get("message_id"), signed=True) or ""
        except OneBotError as exc:
            if attempted and exc.retcode in (1400, 1404):
                raise RejectedDelivery from None
            if attempted:
                raise
            raise RetryableDelivery(5) from None
        except (OSError, WebSocketException):
            if attempted:
                raise
            raise RetryableDelivery(5) from None

    def listen(
        self, database: Path, stop: Event, wake: Callable[[], None], max_user_messages: int,
    ) -> None:
        delay = 1
        while not stop.is_set():
            try:
                with self.socket() as ws:
                    self.verify_account(ws)
                    if call(ws, "get_status").get("online") is not True:
                        raise OneBotError()
                    self.ready.set()
                    delay = 1
                    logger.info("QQ OneBot connected")
                    while not stop.is_set():
                        try:
                            packet = read_packet(ws, 1)
                        except TimeoutError:
                            continue
                        status = packet.get("status")
                        if (
                            packet.get("meta_event_type") == "heartbeat" and isinstance(status, dict)
                            and status.get("online") is False
                        ):
                            raise OneBotError()
                        event = private_text(packet, self.settings.bot_account_id)
                        if event is None:
                            continue
                        result = accept_event(database, event, on_event=wake, max_user_messages=max_user_messages)
                        receipt = {
                            "bound": "QQ 已绑定，可以开始对话。",
                            "invalid_code": "绑定码无效或已过期。",
                            "already_bound": "QQ 已绑定。",
                            "action_submitted": f"设备指令已受理（编号 {result.action_id}）。",
                            "action_rejected": "设备指令已拒绝，请检查设备名称。",
                        }.get(result.status)
                        if receipt is not None:
                            try:
                                self.send_text(event.conversation_ref, receipt)
                            except (OSError, WebSocketException, OneBotError, RetryableDelivery, RejectedDelivery):
                                logger.warning("QQ acknowledgement could not be confirmed")
            except (OSError, WebSocketException, OneBotError, sqlite3.Error) as exc:
                logger.warning("QQ OneBot disconnected (%s); retry in %ss", type(exc).__name__, delay)
            finally:
                self.ready.clear()
            stop.wait(delay)
            delay = min(delay * 2, 30)
