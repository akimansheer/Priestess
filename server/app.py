import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from functools import partial
from pathlib import Path
from threading import Event

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .actions import router as actions_router
from .channels import router as channels_router
from .database import connect, migrate
from .deliveries import Sender, recover_interrupted, router as deliveries_router, run_deliveries
from .devices import device_router
from .diaries import DiaryGenerator, router as diaries_router, run_diaries
from .event_store import prune
from .events import EventDispatcher, router as events_router
from .maintenance import try_daily_backup
from .memories import router as memories_router
from .messages import router as messages_router
from .observability import RequestLogMiddleware
from .proactive import ProactiveGenerator, process_proactive, router as proactive_router
from .qq import QQAdapter, QQSettings
from .rate_limit import MessageRateLimit
from .replies import LEASE_SECONDS, ReplyInput, fixed_reply, run_worker
from .synthesis import DEFAULT_TIMEOUT_SECONDS, Synthesizer, recover_synthesis, run_synthesis
from .synthesis import router as synthesis_router
from .voice import QUEUE_CAPACITY, Transcriber, recover_voice_turns, router as voice_router, run_voice_worker
from .webhook import TestDelivery, WebhookSettings, mailbox_send, webhook_router


def create_app(
    database: Path, generate: Callable[[ReplyInput], str] = fixed_reply, *,
    lease_seconds: int = LEASE_SECONDS, frontend: Path | None = None,
    backup_directory: Path | None = None,
    messages_per_minute: int = 30, max_user_messages: int = 5000,
    webhook: WebhookSettings | None = None,
    webhook_collector: Callable[[TestDelivery], None] | None = None,
    webhook_sender: Sender = mailbox_send,
    qq: QQSettings | None = None,
    generate_diary: DiaryGenerator | None = None,
    generate_proactive: ProactiveGenerator | None = None,
    transcribe: Transcriber | None = None,
    synthesize: Synthesizer | None = None,
    synthesis_timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> FastAPI:
    if any(type(limit) is not int or limit < 1 for limit in (messages_per_minute, max_user_messages)):
        raise ValueError("Message limits must be positive integers")
    if type(synthesis_timeout) not in (int, float) or not 0 < synthesis_timeout <= 60:
        raise ValueError("tts.timeout_seconds must be greater than 0 and at most 60")
    if frontend is None:
        frontend = Path(__file__).resolve().parents[1] / "web" / "dist"
    if not (frontend / "index.html").is_file():
        raise RuntimeError("Frontend build missing. Run npm.cmd ci and npm.cmd run build in web/.")
    router, announce_bootstrap = device_router(database)
    qq_adapter = QQAdapter(qq) if qq is not None else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.schema_version = migrate(database)
        recover_interrupted(database)
        recover_voice_turns(database)
        recover_synthesis(database)
        if backup_directory is not None:
            await asyncio.to_thread(try_daily_backup, database, backup_directory)
        prune(database)
        with connect(database) as conn:
            cursor = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        dispatcher = app.state.events = EventDispatcher(database, cursor)
        dispatch_task = asyncio.create_task(dispatcher.run())
        announce_bootstrap()
        stop = asyncio.Event()
        worker = asyncio.create_task(run_worker(
            database, generate, stop, lease_seconds, dispatcher.wake, enable_synthesis=synthesize is not None,
        ))
        synthesis_worker = asyncio.create_task(run_synthesis(
            database, synthesize, stop, synthesis_timeout, dispatcher.wake,
        )) if synthesize is not None else None
        app.state.voice_queue = None
        app.state.voice_submit_lock = asyncio.Lock()
        voice_worker = None
        if transcribe is not None:
            app.state.voice_queue = asyncio.Queue(maxsize=QUEUE_CAPACITY)
            voice_worker = asyncio.create_task(run_voice_worker(
                database, app.state.voice_queue, transcribe, stop,
                max_user_messages, app.state.message_rate, dispatcher.wake,
            ))
        background_worker = None
        if generate_diary is not None or generate_proactive is not None:
            with connect(database, write=True) as conn:
                conn.execute("UPDATE background_jobs SET status='pending', lease_until=NULL WHERE status='running'")
                conn.execute("UPDATE proactive_runs SET status='blocked' WHERE status='running'")
            tick = (partial(process_proactive, database, generate_proactive, dispatcher.is_online, dispatcher.wake)
                    if generate_proactive is not None else None)
            background_worker = asyncio.create_task(run_diaries(database, generate_diary, stop, proactive_tick=tick))
        senders: dict[tuple[str, str], Sender] = {}
        if webhook is not None:
            senders["webhook", webhook.bot_account_id] = webhook_sender
        qq_stop = Event()
        qq_listener = None
        if qq_adapter is not None:
            senders["qq", qq_adapter.settings.bot_account_id] = qq_adapter.send
            qq_listener = asyncio.create_task(asyncio.to_thread(
                qq_adapter.listen, database, qq_stop, dispatcher.wake, max_user_messages,
            ))
        deliveries = asyncio.create_task(run_deliveries(
            database, senders, stop, available=lambda channel: (
                channel != "qq" or (qq_adapter is not None and qq_adapter.ready.is_set())
            ),
        )) if senders else None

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
            qq_stop.set()
            stop.set()
            if synthesis_worker is not None:
                synthesis_worker.cancel()
                with suppress(asyncio.CancelledError):
                    await synthesis_worker
            try:
                await worker
            finally:
                if background_worker is not None:
                    await background_worker
                if qq_listener is not None:
                    await qq_listener
                dispatcher.stop()
                await dispatch_task
                if backups is not None:
                    await backups
                if deliveries is not None:
                    await deliveries
                if voice_worker is not None:
                    await voice_worker

    app = FastAPI(title="Priestess", lifespan=lifespan)
    app.state.database = database
    app.state.message_rate = MessageRateLimit(messages_per_minute)
    app.state.max_user_messages = max_user_messages
    app.state.diary_enabled = generate_diary is not None
    app.state.synthesis_enabled = synthesize is not None
    app.add_middleware(RequestLogMiddleware)
    app.include_router(router)
    app.include_router(messages_router)
    app.include_router(memories_router)
    app.include_router(diaries_router)
    app.include_router(proactive_router)
    app.include_router(events_router)
    app.include_router(actions_router)
    app.include_router(channels_router)
    app.include_router(deliveries_router)
    app.include_router(voice_router)
    app.include_router(synthesis_router)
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
        result = {"status": "ok", "schema_version": app.state.schema_version,
                  "job_backlog": pending, "last_event_id": latest}
        if qq_adapter is not None:
            result["qq"] = "online" if qq_adapter.ready.is_set() else "offline"
        return result

    app.mount("/", StaticFiles(directory=frontend, html=True), name="web")
    return app
