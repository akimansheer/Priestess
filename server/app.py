import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .database import migrate
from .devices import device_router
from .messages import router as messages_router
from .replies import fixed_reply, run_worker


def create_app(database: Path, generate: Callable[[str], str] = fixed_reply) -> FastAPI:
    frontend = Path(__file__).resolve().parents[1] / "web" / "dist"
    if not (frontend / "index.html").is_file():
        raise RuntimeError("Frontend build missing. Run npm.cmd ci and npm.cmd run build in web/.")
    router, announce_bootstrap = device_router(database)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.schema_version = migrate(database)
        announce_bootstrap()
        stop = asyncio.Event()
        worker = asyncio.create_task(run_worker(database, generate, stop))
        try:
            yield
        finally:
            stop.set()
            await worker

    app = FastAPI(title="Priestess", lifespan=lifespan)
    app.state.database = database
    app.include_router(router)
    app.include_router(messages_router)

    @app.get("/healthz")
    def health() -> dict[str, str | int]:
        return {"status": "ok", "schema_version": app.state.schema_version}

    app.mount("/", StaticFiles(directory=frontend, html=True), name="web")
    return app
