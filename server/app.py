from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .database import migrate


def create_app(database: Path) -> FastAPI:
    frontend = Path(__file__).resolve().parents[1] / "web" / "dist"
    if not (frontend / "index.html").is_file():
        raise RuntimeError("Frontend build missing. Run npm.cmd ci and npm.cmd run build in web/.")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.schema_version = migrate(database)
        yield

    app = FastAPI(title="Priestess", lifespan=lifespan)

    @app.get("/healthz")
    def health() -> dict[str, str | int]:
        return {"status": "ok", "schema_version": app.state.schema_version}

    app.mount("/", StaticFiles(directory=frontend, html=True), name="web")
    return app
