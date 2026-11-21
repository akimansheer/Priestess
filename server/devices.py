import hashlib
import logging
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, StringConstraints
from typing import Annotated, Callable

COOKIE = "priestess_device"
PAIRING_TTL = 300


class Enrollment(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=48)]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def device_router(database: Path) -> tuple[APIRouter, Callable[[], None]]:
    router = APIRouter(prefix="/api")
    bootstrap_code = secrets.token_urlsafe(24)

    @contextmanager
    def connect(*, write: bool = False):
        conn = sqlite3.connect(database)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            with conn:
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                yield conn
        finally:
            conn.close()

    def announce_bootstrap() -> None:
        with connect() as conn:
            if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None:
                logging.getLogger("uvicorn.error").info("Priestess setup code: %s", bootstrap_code)

    def require_device(request: Request) -> sqlite3.Row:
        credential = request.cookies.get(COOKIE, "")
        with connect() as conn:
            device = conn.execute(
                """SELECT id, user_id, name, is_admin FROM devices
                   WHERE credential_digest = ? AND revoked_at IS NULL""",
                (digest(credential),),
            ).fetchone()
        if device is None:
            raise HTTPException(401, "请先配对设备")
        return device

    def require_admin(device: sqlite3.Row = Depends(require_device)) -> sqlite3.Row:
        if not device["is_admin"]:
            raise HTTPException(403, "需要管理设备")
        return device

    def enroll(conn: sqlite3.Connection, user_id: int, name: str, is_admin: bool,
               request: Request, response: Response) -> dict:
        if conn.execute(
            "SELECT 1 FROM devices WHERE user_id = ? AND name = ? AND revoked_at IS NULL",
            (user_id, name),
        ).fetchone():
            raise HTTPException(409, "设备名称已使用")
        credential = secrets.token_urlsafe(32)
        cursor = conn.execute(
            "INSERT INTO devices (user_id, name, credential_digest, is_admin) VALUES (?, ?, ?, ?)",
            (user_id, name, digest(credential), is_admin),
        )
        response.set_cookie(COOKIE, credential, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https", max_age=365 * 24 * 3600)
        return {"id": cursor.lastrowid, "name": name, "is_admin": is_admin}

    @router.get("/setup")
    def setup_status() -> dict:
        with connect() as conn:
            return {"required": conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None}

    @router.post("/setup", status_code=201)
    def setup(body: Enrollment, request: Request, response: Response) -> dict:
        with connect(write=True) as conn:
            if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise HTTPException(409, "初始化已完成")
            if not secrets.compare_digest(digest(body.code), digest(bootstrap_code)):
                raise HTTPException(403, "引导凭据无效")
            user_id = conn.execute("INSERT INTO users DEFAULT VALUES").lastrowid
            return enroll(conn, user_id, body.name, True, request, response)

    @router.get("/devices/me")
    def current_device(device: sqlite3.Row = Depends(require_device)) -> dict:
        return {"id": device["id"], "name": device["name"], "is_admin": bool(device["is_admin"])}

    @router.get("/devices")
    def list_devices(device: sqlite3.Row = Depends(require_admin)) -> list[dict]:
        with connect() as conn:
            rows = conn.execute(
                """SELECT id, name, is_admin FROM devices
                   WHERE user_id = ? AND revoked_at IS NULL ORDER BY id""",
                (device["user_id"],),
            )
            return [dict(row) for row in rows]

    @router.post("/pairing-codes", status_code=201)
    def create_code(device: sqlite3.Row = Depends(require_admin)) -> dict:
        code = secrets.token_urlsafe(12)
        expires_at = int(time.time()) + PAIRING_TTL
        with connect(write=True) as conn:
            conn.execute("INSERT INTO pairing_codes (digest, user_id, expires_at) VALUES (?, ?, ?)",
                         (digest(code), device["user_id"], expires_at))
        return {"code": code, "expires_at": expires_at}

    @router.post("/devices/pair", status_code=201)
    def pair(body: Enrollment, request: Request, response: Response) -> dict:
        now = int(time.time())
        with connect(write=True) as conn:
            row = conn.execute(
                """UPDATE pairing_codes SET used_at = ?
                   WHERE digest = ? AND used_at IS NULL AND expires_at > ?
                   RETURNING user_id""",
                (now, digest(body.code), now),
            ).fetchone()
            if row is None:
                raise HTTPException(400, "配对码无效、已使用或已过期")
            return enroll(conn, row["user_id"], body.name, False, request, response)

    @router.delete("/devices/{device_id}", status_code=204)
    def revoke(device_id: int, device: sqlite3.Row = Depends(require_admin)) -> Response:
        if device_id == device["id"]:
            raise HTTPException(409, "当前管理设备不能撤销自身")
        with connect(write=True) as conn:
            changed = conn.execute(
                """UPDATE devices SET revoked_at = ?
                   WHERE id = ? AND user_id = ? AND revoked_at IS NULL""",
                (int(time.time()), device_id, device["user_id"]),
            ).rowcount
        if not changed:
            raise HTTPException(404, "设备不存在")
        return Response(status_code=204)

    return router, announce_bootstrap
