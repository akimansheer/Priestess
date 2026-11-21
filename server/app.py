import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .actions import router as actions_router
from .database import migrate
from .devices import device_router
from .events import router as events_router
from .messages import router as messages_router
from .replies import LEASE_SECONDS, ReplyInput, fixed_reply, run_worker


def create_app(
    database: Path, generate: Callable[[ReplyInput], str] = fixed_reply, *,
    lease_seconds: int = LEASE_SECONDS, frontend: Path | None = None,
) -> FastAPI:
    if frontend is None:
        frontend = Path(__file__).resolve().parents[1] / "web" / "dist"
    if not (frontend / "index.html").is_file():
        raise RuntimeError("Frontend build missing. Run npm.cmd ci and npm.cmd run build in web/.")
    router, announce_bootstrap = device_router(database)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.schema_version = migrate(database)
        announce_bootstrap()
        stop = asyncio.Event()
        worker = asyncio.create_task(run_worker(database, generate, stop, lease_seconds))
        try:
            yield
        finally:
            stop.set()
            await worker

    app = FastAPI(title="Priestess", lifespan=lifespan)
    app.state.database = database
    app.include_router(router)
    app.include_router(messages_router)
    app.include_router(events_router)
    app.include_router(actions_router)

    @app.get("/healthz")
    def health() -> dict[str, str | int]:
        return {"status": "ok", "schema_version": app.state.schema_version}

    app.mount("/", StaticFiles(directory=frontend, html=True), name="web")
    return app
