"""Punto de entrada FastAPI para BarCast (streaming, Chromecast, FSM, SSE)."""

from __future__ import annotations

import io
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import segno
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.chromecast import (
    ChromecastBackend,
    ConnectionState,
    MediaPlaybackStatus,
    build_mobile_url,
    create_chromecast_backend,
)
from app.database import Database
from app.events import EventBus
from app.player import PlayerEngine, describe_ad_status, run_crash_recovery
from app.routes_desktop import router as desktop_router
from app.scanner import ensure_media_directories, scan_all
from app.ui.desktop.layout import render_topbar_cast_status
from app.ui.desktop.player_bar import (
    build_player_signals,
    render_now_playing_card,
    render_queue_panel,
)

STATIC_DIR = Path(__file__).parent / "static"
STREAM_CHUNK_SIZE = 65536


def _parse_byte_range(range_header: str, file_size: int) -> tuple[int, int] | None:
    """Parsea una cabecera `Range: bytes=...` devolviendo `(start, end)` inclusivo."""
    if file_size <= 0 or not range_header.startswith("bytes="):
        return None
    spec = range_header[6:].strip()
    if "," in spec or "-" not in spec:
        return None

    start_raw, end_raw = spec.split("-", 1)
    start_raw = start_raw.strip()
    end_raw = end_raw.strip()

    try:
        if start_raw == "":
            suffix = int(end_raw)
            if suffix <= 0:
                return None
            return max(0, file_size - suffix), file_size - 1

        start = int(start_raw)
        if start < 0 or start >= file_size:
            return None
        if end_raw == "":
            return start, file_size - 1

        end = int(end_raw)
        if end < start:
            return None
        return start, min(end, file_size - 1)
    except ValueError:
        return None


def _resolve_cast_media_path(db: Database, media_id: int) -> Path:
    """Valida que el medio exista, esté en `stage == 'cast'` y dentro de su carpeta."""
    media = db.get_media_by_id(media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Medio no encontrado")
    if media.stage != "cast":
        raise HTTPException(status_code=403, detail="Solo se transmiten archivos en cast/")

    settings = db.get_settings()
    allowed_key = "ads_cast_folder" if media.media_type == "ad" else "videos_cast_folder"
    allowed_dir = Path(settings[allowed_key]).resolve()
    resolved = Path(media.filepath).resolve()

    if not resolved.is_relative_to(allowed_dir):
        raise HTTPException(status_code=403, detail="Ruta fuera de la carpeta cast/ permitida")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado en disco")
    return resolved


async def _iter_file_chunks(
    path: Path,
    start: int,
    end: int,
    chunk_size: int = STREAM_CHUNK_SIZE,
) -> AsyncGenerator[bytes, None]:
    """Emite chunks de un rango `[start, end]` sin cargar el vídeo en RAM."""
    remaining = end - start + 1
    with path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            data = fh.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def _build_stream_response(request: Request, file_path: Path) -> Response:
    file_size = file_path.stat().st_size
    range_header = request.headers.get("range")
    is_head = request.method == "HEAD"

    if range_header is None:
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
        }
        if is_head:
            return Response(status_code=200, media_type="video/mp4", headers=headers)
        return StreamingResponse(
            _iter_file_chunks(file_path, 0, max(0, file_size - 1)),
            status_code=200,
            media_type="video/mp4",
            headers=headers,
        )

    byte_range = _parse_byte_range(range_header, file_size)
    if byte_range is None:
        return Response(
            status_code=416,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{file_size}",
            },
        )

    start, end = byte_range
    length = end - start + 1
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Content-Length": str(length),
    }
    if is_head:
        return Response(status_code=206, media_type="video/mp4", headers=headers)
    return StreamingResponse(
        _iter_file_chunks(file_path, start, end),
        status_code=206,
        media_type="video/mp4",
        headers=headers,
    )


def _resolve_thumb_path(db: Database, media_id: int) -> Path:
    media = db.get_media_by_id(media_id)
    if media is None or not media.thumbnail_path:
        raise HTTPException(status_code=404, detail="Miniatura no disponible")

    thumbs_dir = Path(db.get_settings()["thumbnails_folder"]).resolve()
    resolved = (thumbs_dir / media.thumbnail_path).resolve()
    if not resolved.is_relative_to(thumbs_dir):
        raise HTTPException(status_code=403, detail="Ruta de miniatura no permitida")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="Archivo de miniatura no encontrado")
    return resolved


def broadcast_desktop_player_state(application: FastAPI) -> None:
    """Difunde señales, tarjeta en reproducción y cola al canal `desktop`."""
    bus: EventBus = application.state.event_bus
    if bus.subscriber_count(channel="desktop") == 0:
        return
    db: Database = application.state.db
    cast: ChromecastBackend = application.state.chromecast
    player: PlayerEngine = application.state.player

    status = cast.get_media_status()
    conn = cast.get_connection_state()
    state = db.get_player_state()
    settings = db.get_settings()
    active_ads_count = len(db.list_active_cast_ads())
    ad_status = describe_ad_status(settings, state, active_ads_count)
    current_media = player.get_current_media()

    bus.publish_signals(build_player_signals(status, conn), channels={"desktop"}, views={"panel"})
    bus.publish_elements(
        str(render_now_playing_card(status, conn, current_media, ad_status_text=ad_status)),
        channels={"desktop"},
        views={"panel"},
    )
    bus.publish_elements(
        str(render_queue_panel(db.list_queue(), state, settings, active_ads_count)),
        channels={"desktop"},
        views={"panel"},
    )


def _register_cast_listeners(application: FastAPI) -> None:
    bus: EventBus = application.state.event_bus
    cast: ChromecastBackend = application.state.chromecast
    player: PlayerEngine = application.state.player

    def _on_media_status(status: MediaPlaybackStatus) -> None:
        player.queue_media_status(status)
        broadcast_desktop_player_state(application)

    def _on_connection_status(conn: ConnectionState) -> None:
        bus.publish_elements(str(render_topbar_cast_status(conn)), channels={"desktop"})
        bus.publish_signals(
            build_player_signals(cast.get_media_status(), conn),
            channels={"desktop"},
            views={"panel"},
        )

    cast.add_media_listener(_on_media_status)
    cast.add_connection_listener(_on_connection_status)


def _register_media_routes(application: FastAPI) -> None:
    @application.api_route("/stream/{media_id}", methods=["GET", "HEAD"])
    def stream_media(request: Request, media_id: int) -> Response:
        db: Database = request.app.state.db
        file_path = _resolve_cast_media_path(db, media_id)
        return _build_stream_response(request, file_path)

    @application.get("/thumbs/{media_id}")
    def serve_thumbnail(request: Request, media_id: int) -> FileResponse:
        db: Database = request.app.state.db
        thumb_path = _resolve_thumb_path(db, media_id)
        return FileResponse(thumb_path, media_type="image/jpeg")

    @application.get("/qr.svg")
    def serve_mobile_qr(request: Request) -> Response:
        db: Database = request.app.state.db
        mobile_url = build_mobile_url(db.get_settings())
        buf = io.BytesIO()
        qr = segno.make(mobile_url)
        qr.save(buf, kind="svg", scale=6, border=2, title=mobile_url)
        return Response(content=buf.getvalue(), media_type="image/svg+xml")


def create_app(
    db_path: Path | str | None = None,
    *,
    scan_on_startup: bool = True,
    use_mock_cast: bool | None = None,
    chromecast_backend: ChromecastBackend | None = None,
) -> FastAPI:
    """Construye la aplicación FastAPI (factory útil para producción y tests)."""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
        db = Database(db_path)
        db.init_schema()
        ensure_media_directories(db.get_settings())
        application.state.db = db
        application.state.recovery_report = run_crash_recovery(db)
        application.state.event_bus = EventBus()
        cast = (
            chromecast_backend
            if chromecast_backend is not None
            else create_chromecast_backend(use_mock=use_mock_cast)
        )
        application.state.chromecast = cast
        player = PlayerEngine(
            db=db,
            chromecast=cast,
            event_bus=application.state.event_bus,
            on_state_change=lambda: broadcast_desktop_player_state(application),
        )
        application.state.player = player
        _register_cast_listeners(application)
        if scan_on_startup:
            await scan_all(db)

        player.start_loop()
        try:
            yield
        finally:
            await player.stop_loop()
            await cast.disconnect()

    application = FastAPI(
        title="BarCast",
        version=__version__,
        lifespan=lifespan,
    )
    application.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    _register_media_routes(application)
    application.include_router(desktop_router)
    return application


app = create_app()
