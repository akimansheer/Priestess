import hashlib
import hmac
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from ipaddress import ip_address
from pathlib import Path
from time import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from .channels import ChannelEvent, accept_event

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
        result = await run_in_threadpool(accept_event, database, event)
        response = asdict(result)
        if result.status in {"bound", "accepted"}:
            delivery = TestDelivery(
                event.bot_account_id, event.conversation_ref, event.external_message_id,
                "测试渠道已绑定" if result.status == "bound" else "测试渠道已收到消息",
            )
            if collect is not None:
                await run_in_threadpool(collect, delivery)
            response["reply"] = asdict(delivery)
        return response

    return router
