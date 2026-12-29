"""Punto de entrada FastAPI para BarCast."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.database import Database
from app.routes_desktop import router as desktop_router
from app.scanner import ensure_media_directories, scan_all

STATIC_DIR = Path(__file__).parent / "static"


def create_app(
    db_path: Path | str | None = None,
    *,
    scan_on_startup: bool = True,
) -> FastAPI:
    """Construye la aplicación FastAPI (factory útil para producción y tests)."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
        db = Database(db_path)
        db.init_schema()
        ensure_media_directories(db.get_settings())
        application.state.db = db
        if scan_on_startup:
            await scan_all(db)
        yield

    application = FastAPI(
        title="BarCast",
        version=__version__,
        lifespan=lifespan,
    )
    application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    application.include_router(desktop_router)
    return application


app = create_app()
