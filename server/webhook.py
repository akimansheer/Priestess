import hashlib
import hmac
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from ipaddress import ip_address
from pathlib import Path
from time import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool

from .channels import ChannelEvent, Reference, accept_event
from .database import connect
from .deliveries import Delivery

MAX_BODY_BYTES = 64 * 1024
MAX_CLOCK_SKEW_SECONDS = 300


@dataclass(frozen=True)
class WebhookSettings:
    secret: bytes = field(repr=False)
    bot_account_id: str = "local-test"

    def __post_init__(self) -> None:
        if len(self.secret) < 32:
            raise ValueError("PRIESTESS_WEBHOOK_SECRET must be at least 32 bytes")
        if not self.bot_account_id or self.bot_account_id != self.bot_account_id.strip() or len(self.bot_account_id) > 256:
            raise ValueError("Invalid webhook bot account ID")


@dataclass(frozen=True)
class TestDelivery:
    bot_account_id: str
    conversation_ref: str
    external_message_id: str
    text: str


class ReceiptRequest(BaseModel):
    bot_account_id: Reference
    sender_ref: Reference
    conversation_ref: Reference
    external_message_id: Reference


def mailbox_send(delivery: Delivery) -> str:
    # The delivered reply is exposed by the signed mailbox after the worker commits this receipt.
    return f"webhook-{delivery.id}"


def read_receipt(database: Path, body: ReceiptRequest) -> dict | None:
    with connect(database) as conn:
        row = conn.execute(
            """SELECT e.id, m.status AS generation_status, d.status, d.remote_receipt, reply.body
               FROM channel_events e JOIN channel_bindings b ON b.id=e.binding_id
               JOIN messages m ON m.id=e.message_id
               LEFT JOIN deliveries d ON d.channel_event_id=e.id
               LEFT JOIN messages reply ON reply.id=d.message_id
               WHERE e.channel='webhook' AND e.bot_account_id=? AND e.sender_ref=?
                 AND e.conversation_ref=? AND e.external_message_id=? AND b.revoked_at IS NULL""",
            (body.bot_account_id, body.sender_ref, body.conversation_ref, body.external_message_id),
        ).fetchone()
        if row is None:
            return None
        result = {"event_id": row["id"], "status": row["status"] or row["generation_status"]}
        if row["status"] == "sent" and row["remote_receipt"]:
            result["reply"] = {
                "id": row["remote_receipt"], "conversation_ref": body.conversation_ref,
                "external_message_id": body.external_message_id, "text": row["body"],
            }
        return result


def is_loopback(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


async def authenticated_body(request: Request, secret: bytes) -> bytes:
    if request.client is None or not is_loopback(request.client.host):
        raise HTTPException(403, "测试渠道仅允许本机访问")
    stamp = request.headers.get("X-Priestess-Timestamp", "")
    signature = request.headers.get("X-Priestess-Signature", "")
    if not (
        1 <= len(stamp) <= 12 and stamp.isascii() and stamp.isdecimal()
        and abs(int(time()) - int(stamp)) <= MAX_CLOCK_SKEW_SECONDS
    ):
        raise HTTPException(401, "测试渠道签名或时间戳无效")
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "测试渠道请求体过大")
        chunks.extend(chunk)
    body = bytes(chunks)
    expected = hmac.new(secret, stamp.encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    if len(signature) != 64 or not signature.isascii() or not hmac.compare_digest(signature, expected):
        raise HTTPException(401, "测试渠道签名或时间戳无效")
    return body


def webhook_router(
    database: Path, settings: WebhookSettings, collect: Callable[[TestDelivery], None] | None,
) -> APIRouter:
    router = APIRouter(prefix="/api/channels/webhook")

    @router.post("/events")
    async def ingest(request: Request) -> dict:
        body = await authenticated_body(request, settings.secret)
        try:
            event = ChannelEvent.model_validate_json(body, extra="forbid")
        except ValidationError:
            raise HTTPException(422, "测试渠道事件格式无效") from None
        if event.channel != "webhook" or event.bot_account_id != settings.bot_account_id:
            raise HTTPException(422, "测试渠道实例不匹配")
        result = await run_in_threadpool(
            accept_event, database, event, on_event=request.app.state.events.wake,
            max_user_messages=request.app.state.max_user_messages,
        )
        response = {"status": result.status, "event_id": result.event_id}
        if result.action_id is not None:
            response["action_id"] = result.action_id
        reply_text = {
            "bound": "测试渠道已绑定",
            "accepted": "测试渠道已收到消息",
            "action_submitted": "设备指令已受理",
            "action_rejected": "设备指令已拒绝，请检查设备名称",
        }.get(result.status)
        if reply_text is not None:
            delivery = TestDelivery(
                event.bot_account_id, event.conversation_ref, event.external_message_id,
                reply_text,
            )
            if collect is not None:
                await run_in_threadpool(collect, delivery)
            response["reply"] = asdict(delivery)
        return response

    @router.post("/receipts")
    async def receipt(request: Request) -> dict:
        body = await authenticated_body(request, settings.secret)
        try:
            query = ReceiptRequest.model_validate_json(body, extra="forbid")
        except ValidationError:
            raise HTTPException(422, "测试渠道回执请求格式无效") from None
        if query.bot_account_id != settings.bot_account_id:
            raise HTTPException(422, "测试渠道实例不匹配")
        result = await run_in_threadpool(read_receipt, database, query)
        if result is None:
            raise HTTPException(404, "未找到原会话回执")
        return result

    return router
