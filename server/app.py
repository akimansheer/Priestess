import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .actions import router as actions_router
from .channels import router as channels_router
from .database import connect, migrate
from .deliveries import Sender, recover_interrupted, router as deliveries_router, run_deliveries
from .devices import device_router
from .event_store import prune
from .events import EventDispatcher, router as events_router
from .maintenance import try_daily_backup
from .messages import router as messages_router
from .observability import RequestLogMiddleware
from .rate_limit import MessageRateLimit
from .replies import LEASE_SECONDS, ReplyInput, fixed_reply, run_worker
from .webhook import TestDelivery, WebhookSettings, mailbox_send, webhook_router


def create_app(
    database: Path, generate: Callable[[ReplyInput], str] = fixed_reply, *,
    lease_seconds: int = LEASE_SECONDS, frontend: Path | None = None,
    backup_directory: Path | None = None,
    messages_per_minute: int = 30, max_user_messages: int = 5000,
    webhook: WebhookSettings | None = None,
    webhook_collector: Callable[[TestDelivery], None] | None = None,
    webhook_sender: Sender = mailbox_send,
) -> FastAPI:
    if any(type(limit) is not int or limit < 1 for limit in (messages_per_minute, max_user_messages)):
        raise ValueError("Message limits must be positive integers")
    if frontend is None:
        frontend = Path(__file__).resolve().parents[1] / "web" / "dist"
    if not (frontend / "index.html").is_file():
        raise RuntimeError("Frontend build missing. Run npm.cmd ci and npm.cmd run build in web/.")
    router, announce_bootstrap = device_router(database)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.schema_version = migrate(database)
        recover_interrupted(database)
        if backup_directory is not None:
            await asyncio.to_thread(try_daily_backup, database, backup_directory)
        prune(database)
        with connect(database) as conn:
            cursor = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        dispatcher = app.state.events = EventDispatcher(database, cursor)
        dispatch_task = asyncio.create_task(dispatcher.run())
        announce_bootstrap()
        stop = asyncio.Event()
        worker = asyncio.create_task(run_worker(database, generate, stop, lease_seconds, dispatcher.wake))
        deliveries = (
            asyncio.create_task(run_deliveries(database, {("webhook", webhook.bot_account_id): webhook_sender}, stop))
            if webhook is not None else None
        )

        async def maintain_backups(directory: Path) -> None:
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=3600)
                except TimeoutError:
                    await asyncio.to_thread(try_daily_backup, database, directory)

        backups = (
            asyncio.create_task(maintain_backups(backup_directory)) if backup_directory is not None else None
        )
        try:
            yield
        finally:
            stop.set()
            try:
                await worker
            finally:
                dispatcher.stop()
                await dispatch_task
                if backups is not None:
                    await backups
                if deliveries is not None:
                    await deliveries

    app = FastAPI(title="Priestess", lifespan=lifespan)
    app.state.database = database
    app.state.message_rate = MessageRateLimit(messages_per_minute)
    app.state.max_user_messages = max_user_messages
    app.add_middleware(RequestLogMiddleware)
    app.include_router(router)
    app.include_router(messages_router)
    app.include_router(events_router)
    app.include_router(actions_router)
    app.include_router(channels_router)
    app.include_router(deliveries_router)
    if webhook is not None:
        app.include_router(webhook_router(database, webhook, webhook_collector))

    @app.get("/healthz")
    def health() -> dict[str, str | int]:
        with connect(database) as conn:
            pending = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status IN ('pending','running')"
            ).fetchone()[0]
            latest = conn.execute(
                """SELECT MAX(COALESCE((SELECT MAX(id) FROM events), 0),
                              COALESCE((SELECT MAX(pruned_through) FROM event_watermarks), 0))"""
            ).fetchone()[0]
        return {"status": "ok", "schema_version": app.state.schema_version,
                "job_backlog": pending, "last_event_id": latest}

    app.mount("/", StaticFiles(directory=frontend, html=True), name="web")
    return app
