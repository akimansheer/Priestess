import secrets
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints

from .actions import queue_action
from .database import connect
from .devices import PAIRING_TTL, digest, require_admin
from .messages import conversation_for_user, queue_message, user_message_count

Channel = Literal["qq", "wechat", "webhook"]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
Admin = Annotated[sqlite3.Row, Depends(require_admin)]
router = APIRouter(prefix="/api/channels")
DEVICE_COMMANDS = {"/出现": "show", "/隐藏": "hide"}


class BindingCodeRequest(BaseModel):
    channel: Channel


class ChannelEvent(BaseModel):
    channel: Channel
    bot_account_id: Reference
    sender_ref: Reference
    conversation_ref: Reference
    external_message_id: Reference
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    is_private: bool
    is_self: bool


@dataclass(frozen=True)
class InboundResult:
    status: Literal[
        "ignored", "unbound", "invalid_code", "already_bound", "duplicate", "bound", "accepted",
        "conversation_full", "action_submitted", "action_rejected",
    ]
    event_id: int | None = None
    action_id: int | None = None


def accept_event(
    database: Path, event: ChannelEvent, *, on_event: Callable[[], None] | None = None,
    max_user_messages: int = 5000,
) -> InboundResult:
    """Accept a normalized event from an authenticated in-process adapter."""
    if not event.is_private or event.is_self:
        return InboundResult("ignored")

    command, *args = event.text.split(maxsplit=1)
    is_bind = command == "/绑定"
    action_kind = DEVICE_COMMANDS.get(command) if event.channel in ("qq", "webhook") else None
    identity = (event.channel, event.bot_account_id, event.sender_ref)
    with connect(database, write=True, on_commit=on_event) as conn:
        duplicate = conn.execute(
            """SELECT 1 FROM channel_events
               WHERE channel = ? AND bot_account_id = ? AND external_message_id = ?""",
            (event.channel, event.bot_account_id, event.external_message_id),
        ).fetchone()
        if duplicate:
            return InboundResult("duplicate")
        active = conn.execute(
            """SELECT id, user_id FROM channel_bindings
               WHERE channel = ? AND bot_account_id = ? AND sender_ref = ? AND revoked_at IS NULL""",
            identity,
        ).fetchone()

        if is_bind:
            if active:
                return InboundResult("already_bound")
            if not args or len(args[0]) > 128:
                return InboundResult("invalid_code")
            code = conn.execute(
                """UPDATE pairing_codes SET used_at = unixepoch()
                   WHERE digest = ? AND kind = 'channel' AND scope = ?
                     AND used_at IS NULL AND expires_at > unixepoch() RETURNING user_id""",
                (digest(args[0]), event.channel),
            ).fetchone()
            if code is None:
                return InboundResult("invalid_code")
            binding_id = conn.execute(
                """INSERT INTO channel_bindings(channel, bot_account_id, sender_ref, user_id)
                   VALUES (?, ?, ?, ?)""",
                (*identity, code["user_id"]),
            ).lastrowid
        elif active:
            binding_id = active["id"]
            user_id = active["user_id"]
            if action_kind is None:
                conversation_id = conversation_for_user(conn, user_id)
                if user_message_count(conn, conversation_id) >= max_user_messages:
                    return InboundResult("conversation_full")
        else:
            return InboundResult("unbound")

        event_id = conn.execute(
            """INSERT INTO channel_events(binding_id, channel, bot_account_id, sender_ref,
                                          conversation_ref, external_message_id, kind, text)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (binding_id, *identity, event.conversation_ref, event.external_message_id,
             "binding" if is_bind else ("action" if action_kind else "message"),
             None if is_bind else event.text),
        ).lastrowid
        if action_kind is not None:
            target = conn.execute(
                "SELECT id FROM devices WHERE user_id = ? AND name = ? AND revoked_at IS NULL",
                (user_id, args[0] if args else ""),
            ).fetchone()
            if target is None:
                return InboundResult("action_rejected", event_id)
            action = queue_action(conn, user_id, target["id"], action_kind)
            return InboundResult("action_submitted", event_id, action["action_id"])
        if not is_bind:
            message = queue_message(
                conn, user_id=user_id, conversation_id=conversation_id, device_id=None,
                client_id=uuid.uuid4().hex, text=event.text, source=event.channel,
                external_id=event.external_message_id,
            )
            conn.execute("UPDATE channel_events SET message_id = ? WHERE id = ?", (message["id"], event_id))
        return InboundResult("bound" if is_bind else "accepted", event_id)


@router.post("/binding-codes", status_code=201)
def issue_code(body: BindingCodeRequest, request: Request, admin: Admin) -> Response:
    code = secrets.token_urlsafe(12)
    with connect(request.app.state.database, write=True) as conn:
        expires_at = conn.execute(
            """INSERT INTO pairing_codes(digest, user_id, expires_at, kind, scope)
               VALUES (?, ?, unixepoch() + ?, 'channel', ?) RETURNING expires_at""",
            (digest(code), admin["user_id"], PAIRING_TTL, body.channel),
        ).fetchone()["expires_at"]
    return JSONResponse({"code": code, "expires_at": expires_at}, status_code=201,
                        headers={"Cache-Control": "no-store"})


@router.get("/bindings")
def bindings(request: Request, admin: Admin) -> list[dict]:
    with connect(request.app.state.database) as conn:
        rows = conn.execute(
            """SELECT id, channel, bot_account_id, sender_ref, bound_at, revoked_at
               FROM channel_bindings WHERE user_id = ? ORDER BY id DESC""",
            (admin["user_id"],),
        )
        return [dict(row) for row in rows]


@router.delete("/bindings/{binding_id}", status_code=204)
def unbind(binding_id: int, request: Request, admin: Admin) -> Response:
    with connect(request.app.state.database, write=True) as conn:
        changed = conn.execute(
            """UPDATE channel_bindings SET revoked_at = unixepoch()
               WHERE id = ? AND user_id = ? AND revoked_at IS NULL""",
            (binding_id, admin["user_id"]),
        ).rowcount
        if not changed:
            raise HTTPException(404, "未找到有效绑定")
    return Response(status_code=204)
