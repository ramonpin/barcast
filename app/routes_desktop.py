"""Rutas HTML, control de Chromecast y Datastar SSE exclusivas de escritorio."""

from __future__ import annotations

from pathlib import Path

import htpy as h
from datastar_py.fastapi import DatastarResponse, ReadSignals
from datastar_py.fastapi import ServerSentEventGenerator as SSE
from datastar_py.sse import DatastarEvent
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.chromecast import ChromecastBackend, build_mobile_url, build_server_base_url
from app.database import Database, MediaFile
from app.events import EventBus
from app.scanner import ensure_media_directories, scan_all
from app.ui.desktop.layout import (
    UI_MODE_COOKIE,
    VALID_UI_MODES,
    render_desktop_shell,
    render_topbar_cast_status,
    resolve_ui_mode,
)
from app.ui.desktop.library import render_library_page, render_library_stats, render_media_list
from app.ui.desktop.player_bar import (
    build_player_signals,
    render_now_playing_card,
    render_player_bar_page,
)
from app.ui.desktop.playlists import render_playlists_page
from app.ui.desktop.settings_ui import (
    render_ads_page,
    render_chromecast_section,
    render_settings_page,
)

router = APIRouter()
VALID_VIEWS = frozenset({"panel", "playlists", "library", "ads", "settings"})
FOLDER_SETTING_KEYS: tuple[str, ...] = (
    "videos_raw_folder",
    "videos_cast_folder",
    "videos_backup_folder",
    "ads_raw_folder",
    "ads_cast_folder",
    "ads_backup_folder",
    "thumbnails_folder",
)


def _get_db(request: Request) -> Database:
    return request.app.state.db


def _get_cast(request: Request) -> ChromecastBackend:
    return request.app.state.chromecast


def _get_bus(request: Request) -> EventBus:
    return request.app.state.event_bus


def _get_current_media(request: Request) -> MediaFile | None:
    media_id: int | None = getattr(request.app.state, "current_media_id", None)
    if media_id is None:
        return None
    return _get_db(request).get_media_by_id(media_id)


def _media_root_for(settings: dict[str, str]) -> str:
    videos_cast = Path(settings.get("videos_cast_folder", "./media/videos/cast"))
    if videos_cast.parent.parent != videos_cast.parent:
        return str(videos_cast.parent.parent)
    return str(videos_cast.parent)


def _filter_media(db: Database, *, search: str, active_filter: str) -> list[MediaFile]:
    clean_search = search.strip() or None
    if active_filter == "videos_cast":
        return db.list_media(stage="cast", media_type="video", search=clean_search)
    if active_filter == "ads_cast":
        return db.list_media(stage="cast", media_type="ad", search=clean_search)
    if active_filter == "raw":
        return db.list_media(stage="raw", search=clean_search)
    return db.list_media(search=clean_search)


def _safe_next_path(raw_next: str) -> str:
    if raw_next.startswith("/") and not raw_next.startswith("//"):
        return raw_next
    return "/"


def _validate_port(raw_port: str) -> int:
    try:
        port_num = int(raw_port.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Puerto inválido") from exc
    if not (1 <= port_num <= 65535):
        raise HTTPException(status_code=422, detail="Puerto fuera de rango (1-65535)")
    return port_num


def _extract_filter_signals(
    request: Request,
    signals: dict[str, object] | None,
) -> tuple[str, str]:
    raw_search = ""
    raw_filter = "all"
    if isinstance(signals, dict):
        if signals.get("search") is not None:
            raw_search = str(signals["search"])
        if signals.get("filter") is not None:
            raw_filter = str(signals["filter"])
    else:
        raw_search = request.query_params.get("search", "")
        raw_filter = request.query_params.get("filter", "all")

    if raw_filter not in {"all", "videos_cast", "ads_cast", "raw"}:
        raw_filter = "all"
    return raw_search, raw_filter


def _player_patch_events(request: Request) -> list[DatastarEvent]:
    cast = _get_cast(request)
    status = cast.get_media_status()
    conn = cast.get_connection_state()
    current_media = _get_current_media(request)
    return [
        SSE.patch_signals(build_player_signals(status, conn)),
        SSE.patch_elements(str(render_now_playing_card(status, conn, current_media))),
    ]


def _render_shell_response(
    request: Request,
    *,
    title: str,
    active_tab: str,
    current_path: str,
    content: h.Node,
    body_signals: str | None = None,
) -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    ui_mode = resolve_ui_mode(request.cookies.get(UI_MODE_COOKIE), settings)
    html = render_desktop_shell(
        title=title,
        active_tab=active_tab,
        ui_mode=ui_mode,
        osk_auto_open=settings.get("osk_auto_open", "1") == "1",
        current_path=current_path,
        content=content,
        body_signals=body_signals,
        conn_state=_get_cast(request).get_connection_state(),
    )
    return HTMLResponse(str(html))


async def _ensure_connected_for_play(request: Request) -> None:
    cast = _get_cast(request)
    if cast.get_connection_state().status == "CONNECTED":
        return
    settings = _get_db(request).get_settings()
    saved_name = settings.get("chromecast_name", "").strip() or None
    saved_ip = settings.get("chromecast_ip", "").strip() or None
    if saved_name or saved_ip:
        await cast.connect(name=saved_name, host=saved_ip)
        return
    if cast.is_mock:
        await cast.connect()
        return
    raise HTTPException(
        status_code=409,
        detail="No hay ningún Chromecast conectado. Selecciona uno en Ajustes.",
    )


# ------------------------------------------------------------------
# Stream SSE por vista
# ------------------------------------------------------------------


@router.get("/events")
async def desktop_events(request: Request, view: str = "panel") -> DatastarResponse:
    safe_view = view if view in VALID_VIEWS else "panel"
    bus = _get_bus(request)
    cast = _get_cast(request)
    sub = bus.subscribe("desktop", safe_view)

    initial_events = [
        SSE.patch_elements(str(render_topbar_cast_status(cast.get_connection_state())))
    ]
    if safe_view == "panel":
        initial_events.append(
            SSE.patch_signals(
                build_player_signals(cast.get_media_status(), cast.get_connection_state())
            )
        )
    return DatastarResponse(bus.stream(sub, initial_events=initial_events))


# ------------------------------------------------------------------
# Vistas HTML
# ------------------------------------------------------------------


@router.get("/", response_class=HTMLResponse)
def desktop_panel(request: Request) -> HTMLResponse:
    db = _get_db(request)
    cast = _get_cast(request)
    settings = db.get_settings()
    signals_json, content = render_player_bar_page(
        status=cast.get_media_status(),
        conn=cast.get_connection_state(),
        current_media=_get_current_media(request),
        cast_items=db.list_media(stage="cast"),
        mobile_url=build_mobile_url(settings),
        is_mock=cast.is_mock,
    )
    return _render_shell_response(
        request,
        title="Panel",
        active_tab="panel",
        current_path="/",
        content=content,
        body_signals=signals_json,
    )


@router.get("/playlists", response_class=HTMLResponse)
def desktop_playlists(request: Request) -> HTMLResponse:
    cast_videos = _get_db(request).list_media(stage="cast", media_type="video")
    return _render_shell_response(
        request,
        title="Playlists",
        active_tab="playlists",
        current_path="/playlists",
        content=render_playlists_page(cast_videos=cast_videos),
    )


@router.get("/library", response_class=HTMLResponse)
def desktop_library(request: Request) -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    signals_json, content = render_library_page(
        items=db.list_media(),
        raw_items=db.list_media(stage="raw"),
        counts=db.get_media_counts(),
        media_root=_media_root_for(settings),
    )
    return _render_shell_response(
        request,
        title="Biblioteca y Conversor",
        active_tab="library",
        current_path="/library",
        content=content,
        body_signals=signals_json,
    )


@router.get("/ads", response_class=HTMLResponse)
def desktop_ads(request: Request) -> HTMLResponse:
    db = _get_db(request)
    return _render_shell_response(
        request,
        title="Anuncios",
        active_tab="ads",
        current_path="/ads",
        content=render_ads_page(
            cast_ads=db.list_media(stage="cast", media_type="ad"),
            settings=db.get_settings(),
        ),
    )


@router.get("/settings", response_class=HTMLResponse)
def desktop_settings(request: Request, saved: str = "") -> HTMLResponse:
    db = _get_db(request)
    cast = _get_cast(request)
    return _render_shell_response(
        request,
        title="Ajustes",
        active_tab="settings",
        current_path="/settings",
        content=render_settings_page(
            settings=db.get_settings(),
            conn=cast.get_connection_state(),
            devices=cast.get_discovered_devices(),
            is_mock=cast.is_mock,
            saved=saved == "1",
        ),
    )


# ------------------------------------------------------------------
# Biblioteca Datastar
# ------------------------------------------------------------------


@router.get("/library/list")
def desktop_library_list(request: Request, signals: ReadSignals) -> DatastarResponse:
    db = _get_db(request)
    search, active_filter = _extract_filter_signals(request, signals)
    items = _filter_media(db, search=search, active_filter=active_filter)
    return DatastarResponse(SSE.patch_elements(str(render_media_list(items))))


@router.post("/library/scan")
async def desktop_library_scan(request: Request, signals: ReadSignals) -> DatastarResponse:
    db = _get_db(request)
    await scan_all(db)
    settings = db.get_settings()
    counts = db.get_media_counts()
    search, active_filter = _extract_filter_signals(request, signals)
    items = _filter_media(db, search=search, active_filter=active_filter)
    return DatastarResponse(
        [
            SSE.patch_elements(str(render_library_stats(counts, _media_root_for(settings)))),
            SSE.patch_elements(str(render_media_list(items))),
        ]
    )


# ------------------------------------------------------------------
# Control de reproducción en vivo (Chromecast)
# ------------------------------------------------------------------


@router.post("/player/play/{media_id}")
async def player_play_media(request: Request, media_id: int) -> DatastarResponse:
    db = _get_db(request)
    media = db.get_media_by_id(media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Medio no encontrado")
    if media.stage != "cast":
        raise HTTPException(status_code=403, detail="No se pueden reproducir archivos en raw/")

    await _ensure_connected_for_play(request)
    cast = _get_cast(request)
    settings = db.get_settings()
    base_url = build_server_base_url(settings, target_ip=cast.get_connection_state().host)
    stream_url = f"{base_url}/stream/{media.id}"
    thumb_url = f"{base_url}/thumbs/{media.id}" if media.thumbnail_path else None

    request.app.state.current_media_id = media.id
    await cast.play_media(
        stream_url,
        title=media.title,
        thumb=thumb_url,
        duration=media.duration_sec,
    )
    return DatastarResponse(_player_patch_events(request))


@router.post("/player/toggle-pause")
async def player_toggle_pause(request: Request) -> DatastarResponse:
    cast = _get_cast(request)
    state = cast.get_media_status().player_state
    if state == "PLAYING":
        await cast.pause()
    elif state == "PAUSED":
        await cast.play()
    return DatastarResponse(_player_patch_events(request))


@router.post("/player/stop")
async def player_stop(request: Request) -> DatastarResponse:
    await _get_cast(request).stop()
    return DatastarResponse(_player_patch_events(request))


@router.post("/player/seek-delta")
async def player_seek_delta(request: Request, delta: float = 0.0) -> DatastarResponse:
    cast = _get_cast(request)
    status = cast.get_media_status()
    await cast.seek(status.current_time + delta)
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


@router.post("/player/seek")
async def player_seek(
    request: Request,
    signals: ReadSignals,
    position: float | None = None,
) -> DatastarResponse:
    cast = _get_cast(request)
    target = position
    if target is None and isinstance(signals, dict) and signals.get("currentTime") is not None:
        target = float(signals["currentTime"])
    if target is not None:
        await cast.seek(target)
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


@router.post("/player/volume")
async def player_set_volume(
    request: Request,
    signals: ReadSignals,
    level: int | None = None,
) -> DatastarResponse:
    cast = _get_cast(request)
    pct = level
    if pct is None and isinstance(signals, dict) and signals.get("volumePct") is not None:
        pct = int(round(float(signals["volumePct"])))
    if pct is not None:
        await cast.set_volume(max(0, min(100, pct)) / 100.0)
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


@router.post("/player/volume/step")
async def player_step_volume(request: Request, delta: int = 0) -> DatastarResponse:
    cast = _get_cast(request)
    current = cast.get_media_status().volume_level
    await cast.set_volume(current + (delta / 100.0))
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


@router.post("/player/mute")
async def player_toggle_mute(request: Request) -> DatastarResponse:
    cast = _get_cast(request)
    muted = cast.get_media_status().volume_muted
    await cast.set_volume_muted(not muted)
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


# ------------------------------------------------------------------
# Chromecast y Ajustes
# ------------------------------------------------------------------


@router.post("/settings/chromecast/discover")
async def discover_chromecasts(request: Request) -> DatastarResponse:
    cast = _get_cast(request)
    devices = await cast.discover()
    msg = f"Se encontraron {len(devices)} dispositivo(s)."
    html = render_chromecast_section(
        cast.get_connection_state(),
        devices,
        is_mock=cast.is_mock,
        message=msg,
    )
    return DatastarResponse(SSE.patch_elements(str(html)))


@router.post("/settings/chromecast/connect")
async def connect_chromecast(
    request: Request,
    name: str = "",
    host: str = "",
) -> DatastarResponse:
    cast = _get_cast(request)
    db = _get_db(request)
    try:
        info = await cast.connect(name=name or None, host=host or None)
    except RuntimeError as exc:
        html = render_chromecast_section(
            cast.get_connection_state(),
            cast.get_discovered_devices(),
            is_mock=cast.is_mock,
            message=str(exc),
        )
        return DatastarResponse(SSE.patch_elements(str(html)), status_code=503)

    db.set_settings({"chromecast_name": info.name, "chromecast_ip": info.host})
    topbar_html = str(render_topbar_cast_status(cast.get_connection_state()))
    section_html = str(
        render_chromecast_section(
            cast.get_connection_state(),
            cast.get_discovered_devices(),
            is_mock=cast.is_mock,
            message=f"Conectado a {info.name}.",
        )
    )
    return DatastarResponse([SSE.patch_elements(topbar_html), SSE.patch_elements(section_html)])


@router.post("/settings/chromecast/disconnect")
async def disconnect_chromecast(request: Request) -> DatastarResponse:
    cast = _get_cast(request)
    await cast.disconnect()
    topbar_html = str(render_topbar_cast_status(cast.get_connection_state()))
    section_html = str(
        render_chromecast_section(
            cast.get_connection_state(),
            cast.get_discovered_devices(),
            is_mock=cast.is_mock,
            message="Chromecast desconectado.",
        )
    )
    return DatastarResponse([SSE.patch_elements(topbar_html), SSE.patch_elements(section_html)])


@router.post("/settings/network")
def save_network_settings(
    request: Request,
    server_advertise_host: str = Form(""),
    server_port: str = Form("8000"),
) -> RedirectResponse:
    port_num = _validate_port(server_port)
    _get_db(request).set_settings(
        {
            "server_advertise_host": server_advertise_host.strip(),
            "server_port": str(port_num),
        }
    )
    return RedirectResponse(url="/settings?saved=1", status_code=303)


@router.post("/settings/folders")
def save_folder_settings(
    request: Request,
    videos_raw_folder: str = Form(...),
    videos_cast_folder: str = Form(...),
    videos_backup_folder: str = Form(...),
    ads_raw_folder: str = Form(...),
    ads_cast_folder: str = Form(...),
    ads_backup_folder: str = Form(...),
    thumbnails_folder: str = Form(...),
) -> RedirectResponse:
    updates = {
        "videos_raw_folder": videos_raw_folder.strip(),
        "videos_cast_folder": videos_cast_folder.strip(),
        "videos_backup_folder": videos_backup_folder.strip(),
        "ads_raw_folder": ads_raw_folder.strip(),
        "ads_cast_folder": ads_cast_folder.strip(),
        "ads_backup_folder": ads_backup_folder.strip(),
        "thumbnails_folder": thumbnails_folder.strip(),
    }
    if any(not v for v in updates.values()):
        raise HTTPException(status_code=422, detail="Ninguna ruta de carpeta puede quedar vacía")
    db = _get_db(request)
    db.set_settings(updates)
    ensure_media_directories(db.get_settings())
    return RedirectResponse(url="/settings?saved=1", status_code=303)


@router.post("/settings/ui")
def save_ui_settings(
    request: Request,
    default_ui_mode: str = Form("4_3_touch"),
    server_port: str = Form("8000"),
    osk_auto_open: str | None = Form(None),
) -> RedirectResponse:
    if default_ui_mode not in VALID_UI_MODES:
        raise HTTPException(status_code=422, detail="Modo de pantalla inválido")
    port_num = _validate_port(server_port)
    _get_db(request).set_settings(
        {
            "default_ui_mode": default_ui_mode,
            "server_port": str(port_num),
            "osk_auto_open": "1" if osk_auto_open == "1" else "0",
        }
    )
    return RedirectResponse(url="/settings?saved=1", status_code=303)


@router.post("/ui-mode")
def switch_ui_mode(
    mode: str = Form(...),
    next: str = Form("/"),
) -> RedirectResponse:
    if mode not in VALID_UI_MODES:
        raise HTTPException(status_code=422, detail="Modo de pantalla inválido")
    target = _safe_next_path(next)
    response = RedirectResponse(url=target, status_code=303)
    response.set_cookie(
        key=UI_MODE_COOKIE,
        value=mode,
        max_age=365 * 24 * 60 * 60,
        httponly=False,
        samesite="lax",
    )
    return response
