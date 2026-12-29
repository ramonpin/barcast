"""Rutas HTML y Datastar SSE exclusivas de escritorio / terminal de barra."""

from __future__ import annotations

from pathlib import Path

from datastar_py.fastapi import DatastarResponse, ReadSignals
from datastar_py.fastapi import ServerSentEventGenerator as SSE
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.database import Database, MediaFile
from app.scanner import scan_all
from app.ui.desktop.layout import (
    UI_MODE_COOKIE,
    VALID_UI_MODES,
    render_desktop_shell,
    resolve_ui_mode,
)
from app.ui.desktop.library import render_library_page, render_library_stats, render_media_list
from app.ui.desktop.player_bar import render_player_bar_page
from app.ui.desktop.playlists import render_playlists_page
from app.ui.desktop.settings_ui import render_ads_page, render_settings_page

router = APIRouter()


def _get_db(request: Request) -> Database:
    return request.app.state.db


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


@router.get("/", response_class=HTMLResponse)
def desktop_panel(request: Request) -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    ui_mode = resolve_ui_mode(request.cookies.get(UI_MODE_COOKIE), settings)
    counts = db.get_media_counts()
    html = render_desktop_shell(
        title="Panel",
        active_tab="panel",
        ui_mode=ui_mode,
        osk_auto_open=settings.get("osk_auto_open", "1") == "1",
        current_path="/",
        content=render_player_bar_page(counts=counts, ui_mode=ui_mode),
    )
    return HTMLResponse(str(html))


@router.get("/playlists", response_class=HTMLResponse)
def desktop_playlists(request: Request) -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    ui_mode = resolve_ui_mode(request.cookies.get(UI_MODE_COOKIE), settings)
    cast_videos = db.list_media(stage="cast", media_type="video")
    html = render_desktop_shell(
        title="Playlists",
        active_tab="playlists",
        ui_mode=ui_mode,
        osk_auto_open=settings.get("osk_auto_open", "1") == "1",
        current_path="/playlists",
        content=render_playlists_page(cast_videos=cast_videos),
    )
    return HTMLResponse(str(html))


@router.get("/library", response_class=HTMLResponse)
def desktop_library(request: Request) -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    ui_mode = resolve_ui_mode(request.cookies.get(UI_MODE_COOKIE), settings)
    counts = db.get_media_counts()
    items = db.list_media()
    raw_items = db.list_media(stage="raw")
    signals_json, content = render_library_page(
        items=items,
        raw_items=raw_items,
        counts=counts,
        media_root=_media_root_for(settings),
    )
    html = render_desktop_shell(
        title="Biblioteca y Conversor",
        active_tab="library",
        ui_mode=ui_mode,
        osk_auto_open=settings.get("osk_auto_open", "1") == "1",
        current_path="/library",
        content=content,
        body_signals=signals_json,
    )
    return HTMLResponse(str(html))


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


@router.get("/ads", response_class=HTMLResponse)
def desktop_ads(request: Request) -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    ui_mode = resolve_ui_mode(request.cookies.get(UI_MODE_COOKIE), settings)
    cast_ads = db.list_media(stage="cast", media_type="ad")
    html = render_desktop_shell(
        title="Anuncios",
        active_tab="ads",
        ui_mode=ui_mode,
        osk_auto_open=settings.get("osk_auto_open", "1") == "1",
        current_path="/ads",
        content=render_ads_page(cast_ads=cast_ads, settings=settings),
    )
    return HTMLResponse(str(html))


@router.get("/settings", response_class=HTMLResponse)
def desktop_settings(request: Request, saved: str = "") -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    ui_mode = resolve_ui_mode(request.cookies.get(UI_MODE_COOKIE), settings)
    html = render_desktop_shell(
        title="Ajustes",
        active_tab="settings",
        ui_mode=ui_mode,
        osk_auto_open=settings.get("osk_auto_open", "1") == "1",
        current_path="/settings",
        content=render_settings_page(settings=settings, saved=saved == "1"),
    )
    return HTMLResponse(str(html))


@router.post("/settings/ui")
def save_ui_settings(
    request: Request,
    default_ui_mode: str = Form("4_3_touch"),
    server_port: str = Form("8000"),
    osk_auto_open: str | None = Form(None),
) -> RedirectResponse:
    if default_ui_mode not in VALID_UI_MODES:
        raise HTTPException(status_code=422, detail="Modo de pantalla inválido")
    try:
        port_num = int(server_port.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Puerto inválido") from exc
    if not (1 <= port_num <= 65535):
        raise HTTPException(status_code=422, detail="Puerto fuera de rango (1-65535)")

    db = _get_db(request)
    db.set_settings(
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
