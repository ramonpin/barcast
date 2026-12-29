"""Rutas HTML, control de Chromecast, cola, playlists, anuncios y SSE de escritorio."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated
from urllib.parse import quote

import htpy as h
from datastar_py.fastapi import DatastarResponse, ReadSignals
from datastar_py.fastapi import ServerSentEventGenerator as SSE
from datastar_py.sse import DatastarEvent
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.broadcast import (
    broadcast_ads_state,
    broadcast_connection_state,
    broadcast_converter_state,
)
from app.chromecast import ChromecastBackend, build_mobile_url
from app.converter import (
    ConverterService,
    save_upload_streaming,
    validate_optional_image_duration,
)
from app.database import Database, MediaFile, MediaPage
from app.events import EventBus
from app.player import PlayerEngine, describe_ad_status, parse_hhmm
from app.scanner import ensure_media_directories, is_image_file, scan_all
from app.ui.catalog import (
    DESKTOP_PAGE_SIZE,
    QUEUE_DEFAULT_WINDOW,
    CatalogQuery,
    PlaylistItemsPage,
    extract_catalog_query,
    paginate_playlist_items,
    render_toast,
)
from app.ui.desktop.converter_ui import build_converter_signals, render_converter_panel
from app.ui.desktop.layout import (
    UI_MODE_COOKIE,
    VALID_UI_MODES,
    render_desktop_shell,
    render_topbar_cast_status,
    resolve_ui_mode,
)
from app.ui.desktop.library import (
    render_active_job_banner,
    render_library_page,
    render_library_stats,
    render_media_list,
    render_raw_tab_count,
)
from app.ui.desktop.player_bar import (
    build_player_signals,
    render_ad_picker_list,
    render_now_playing_card,
    render_panel_catalog,
    render_player_bar_page,
    render_queue_panel,
)
from app.ui.desktop.playlists import (
    render_playlist_catalog_panel,
    render_playlist_editor_page,
    render_playlist_items_panel,
    render_playlists_page,
)
from app.ui.desktop.settings_ui import (
    render_ads_page,
    render_ads_pool,
    render_chromecast_section,
    render_settings_page,
)

router = APIRouter()
VALID_VIEWS = frozenset({"panel", "playlists", "library", "ads", "settings"})
VALID_AD_MODES = frozenset({"every_n", "interval_min", "probability", "manual_only"})


def _get_db(request: Request) -> Database:
    return request.app.state.db


def _get_cast(request: Request) -> ChromecastBackend:
    return request.app.state.chromecast


def _get_bus(request: Request) -> EventBus:
    return request.app.state.event_bus


def _get_player(request: Request) -> PlayerEngine:
    return request.app.state.player


def _get_converter(request: Request) -> ConverterService:
    return request.app.state.converter


_LIBRARY_FILTERS = frozenset({"all", "videos_cast", "ads_cast", "raw"})


def _converter_panel_events(request: Request) -> list[DatastarEvent]:
    db = _get_db(request)
    settings = db.get_settings()
    raw_items = db.list_media(stage="raw")
    jobs = db.list_conversion_jobs()
    active_job = db.get_active_conversion_job()
    counts = db.get_media_counts()
    page_data = db.list_media_page(page=1, page_size=DESKTOP_PAGE_SIZE)
    return [
        SSE.patch_signals(build_converter_signals(active_job)),
        SSE.patch_elements(str(render_library_stats(counts, _media_root_for(settings)))),
        SSE.patch_elements(str(render_active_job_banner(active_job))),
        SSE.patch_elements(str(render_raw_tab_count(counts["raw_total"]))),
        SSE.patch_elements(str(render_media_list(page_data))),
        SSE.patch_elements(
            str(render_converter_panel(raw_items, jobs=jobs, active_job=active_job))
        ),
    ]


def _media_root_for(settings: dict[str, str]) -> str:
    videos_cast = Path(settings.get("videos_cast_folder", "./media/videos/cast"))
    if videos_cast.parent.parent != videos_cast.parent:
        return str(videos_cast.parent.parent)
    return str(videos_cast.parent)


def _library_media_page(db: Database, query: CatalogQuery) -> MediaPage:
    stage: str | None = None
    media_type: str | None = None
    if query.filter_val == "videos_cast":
        stage, media_type = "cast", "video"
    elif query.filter_val == "ads_cast":
        stage, media_type = "cast", "ad"
    elif query.filter_val == "raw":
        stage = "raw"
    return db.list_media_page(
        stage=stage,
        media_type=media_type,
        search=query.search or None,
        letter=query.letter or None,
        sort=query.sort,
        page=query.page,
        page_size=DESKTOP_PAGE_SIZE,
    )


def _safe_next_path(raw_next: str) -> str:
    if raw_next.startswith("/") and not raw_next.startswith("//"):
        return raw_next
    return "/"


def _validate_int_range(raw: str, *, low: int, high: int, label: str) -> int:
    try:
        num = int(raw.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"{label} inválido") from exc
    if not (low <= num <= high):
        raise HTTPException(status_code=422, detail=f"{label} fuera de rango ({low}-{high})")
    return num


def _validate_port(raw_port: str) -> int:
    return _validate_int_range(raw_port, low=1, high=65535, label="Puerto")


def _player_and_queue_events(request: Request) -> list[DatastarEvent]:
    db = _get_db(request)
    cast = _get_cast(request)
    player = _get_player(request)
    status = cast.get_media_status()
    conn = cast.get_connection_state()
    state = db.get_player_state()
    settings = db.get_settings()
    active_ads_count = len(db.list_active_cast_ads())
    ad_status = describe_ad_status(settings, state, active_ads_count)
    return [
        SSE.patch_signals(build_player_signals(status, conn)),
        SSE.patch_elements(
            str(
                render_now_playing_card(
                    status,
                    conn,
                    player.get_current_media(),
                    ad_status_text=ad_status,
                    active_ads_count=active_ads_count,
                )
            )
        ),
        SSE.patch_elements(
            str(render_queue_panel(db.list_queue(), state, settings, active_ads_count))
        ),
    ]


def _queue_only_event(request: Request) -> DatastarEvent:
    db = _get_db(request)
    state = db.get_player_state()
    settings = db.get_settings()
    active_ads_count = len(db.list_active_cast_ads())
    return SSE.patch_elements(
        str(render_queue_panel(db.list_queue(), state, settings, active_ads_count))
    )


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


# ------------------------------------------------------------------
# Stream SSE por vista
# ------------------------------------------------------------------


@router.get("/events")
async def desktop_events(request: Request, view: str = "panel") -> DatastarResponse:
    safe_view = view if view in VALID_VIEWS else "panel"
    bus = _get_bus(request)
    cast = _get_cast(request)
    sub = bus.subscribe("desktop", safe_view)

    initial_events: list[DatastarEvent] = [
        SSE.patch_elements(str(render_topbar_cast_status(cast.get_connection_state())))
    ]
    if safe_view == "panel":
        initial_events.append(
            SSE.patch_signals(
                build_player_signals(cast.get_media_status(), cast.get_connection_state())
            )
        )
    elif safe_view == "library":
        initial_events.append(
            SSE.patch_signals(build_converter_signals(_get_db(request).get_active_conversion_job()))
        )
    elif safe_view == "settings":
        settings = _get_db(request).get_settings()
        initial_events.append(
            SSE.patch_elements(
                str(
                    render_chromecast_section(
                        cast.get_connection_state(),
                        cast.get_discovered_devices(),
                        is_mock=cast.is_mock,
                        saved_name=settings.get("chromecast_name", ""),
                        saved_ip=settings.get("chromecast_ip", ""),
                    )
                )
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
    player = _get_player(request)
    settings = db.get_settings()
    catalog_page = db.list_media_page(
        stage="cast",
        media_type="video",
        sort="title_asc",
        page=1,
        page_size=DESKTOP_PAGE_SIZE,
    )
    cast_ads = db.list_media(stage="cast", media_type="ad")
    active_ads_count = sum(1 for ad in cast_ads if ad.active)
    signals_json, content = render_player_bar_page(
        status=cast.get_media_status(),
        conn=cast.get_connection_state(),
        state=db.get_player_state(),
        current_media=player.get_current_media(),
        queue=db.list_queue(),
        catalog_page=catalog_page,
        cast_ads=cast_ads,
        active_ads_count=active_ads_count,
        settings=settings,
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


def _read_picker_filters(
    request: Request,
    signals: dict[str, object] | None,
    *,
    search_key: str,
    active_key: str,
) -> tuple[str, bool]:
    raw_search: object | None = None
    raw_active: object | None = None
    if isinstance(signals, dict):
        raw_search = signals.get(search_key)
        raw_active = signals.get(active_key)
    if raw_search is None:
        raw_search = request.query_params.get(search_key) or request.query_params.get("search")
    if raw_active is None:
        raw_active = request.query_params.get(active_key) or request.query_params.get("only_active")
    search = str(raw_search).strip() if raw_search is not None else ""
    if isinstance(raw_active, bool):
        only_active = raw_active
    else:
        only_active = str(raw_active or "").strip().lower() in {"1", "true", "yes", "on"}
    return search, only_active


@router.get("/panel/catalog")
def panel_catalog(request: Request, signals: ReadSignals) -> DatastarResponse:
    query = extract_catalog_query(
        request,
        signals if isinstance(signals, dict) else None,
        search_key="panelSearch",
        filter_key="panelFilter",
        letter_key="panelLetter",
        sort_key="panelSort",
        page_key="panelPage",
        valid_filters=frozenset({"videos", "ads", "all"}),
        default_filter="videos",
    )
    media_type: str | None = None
    if query.filter_val == "videos":
        media_type = "video"
    elif query.filter_val == "ads":
        media_type = "ad"
    page_data = _get_db(request).list_media_page(
        stage="cast",
        media_type=media_type,
        search=query.search or None,
        letter=query.letter or None,
        sort=query.sort,
        page=query.page,
        page_size=DESKTOP_PAGE_SIZE,
    )
    return DatastarResponse(
        SSE.patch_elements(str(render_panel_catalog(page_data, active_letter=query.letter)))
    )


@router.get("/panel/ads-picker")
def panel_ads_picker(request: Request, signals: ReadSignals) -> DatastarResponse:
    search, only_active = _read_picker_filters(
        request,
        signals if isinstance(signals, dict) else None,
        search_key="adPickerSearch",
        active_key="adPickerOnlyActive",
    )
    ads = (
        _get_db(request)
        .list_media_page(
            stage="cast",
            media_type="ad",
            active=True if only_active else None,
            search=search or None,
            sort="title_asc",
            page=1,
            page_size=200,
        )
        .items
    )
    return DatastarResponse(SSE.patch_elements(str(render_ad_picker_list(ads))))


@router.get("/queue/panel")
def queue_panel(
    request: Request,
    limit: int = QUEUE_DEFAULT_WINDOW,
    show_played: int = 0,
) -> DatastarResponse:
    db = _get_db(request)
    safe_limit = max(0, limit)
    html = render_queue_panel(
        db.list_queue(),
        db.get_player_state(),
        db.get_settings(),
        len(db.list_active_cast_ads()),
        window_limit=safe_limit,
        show_played=show_played == 1,
    )
    return DatastarResponse(SSE.patch_elements(str(html)))


@router.get("/playlists", response_class=HTMLResponse)
def desktop_playlists(request: Request) -> HTMLResponse:
    db = _get_db(request)
    return _render_shell_response(
        request,
        title="Playlists",
        active_tab="playlists",
        current_path="/playlists",
        content=render_playlists_page(
            playlists=db.list_playlists(),
            stats=db.get_playlist_stats(),
            active_playlist_id=db.get_player_state().active_playlist_id,
        ),
    )


@router.post("/playlists")
def create_playlist(
    request: Request,
    name: str = Form(...),
    shuffle: str | None = Form(None),
    loop: str | None = Form(None),
) -> RedirectResponse:
    db = _get_db(request)
    try:
        playlist = db.create_playlist(name, shuffle=shuffle == "1", loop=loop == "1")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return RedirectResponse(url=f"/playlists/{playlist.id}", status_code=303)


def _is_datastar_request(request: Request) -> bool:
    return request.headers.get("datastar-request") == "true"


def _read_optional_dict(signals: object) -> dict[str, object] | None:
    return signals if isinstance(signals, dict) else None


def _playlist_catalog_data(
    db: Database,
    playlist_id: int,
    query: CatalogQuery,
) -> tuple[MediaPage, set[int], int]:
    playlist_media_ids = db.get_playlist_media_ids(playlist_id)
    total_cast_videos = db.get_media_counts()["videos_cast"]
    exclude_ids = playlist_media_ids if query.hide_added else None
    page_data = db.list_media_page(
        stage="cast",
        media_type="video",
        search=query.search or None,
        letter=query.letter or None,
        exclude_ids=exclude_ids,
        sort=query.sort,
        page=query.page,
        page_size=DESKTOP_PAGE_SIZE,
    )
    return page_data, playlist_media_ids, total_cast_videos


def _playlist_items_data(
    db: Database,
    playlist_id: int,
    request: Request,
    signals: dict[str, object] | None,
) -> PlaylistItemsPage:
    query = extract_catalog_query(
        request,
        signals,
        search_key="plItemsSearch",
        page_key="plItemsPage",
    )
    return paginate_playlist_items(
        db.get_playlist_items(playlist_id),
        search=query.search,
        page=query.page,
        page_size=DESKTOP_PAGE_SIZE,
    )


def _playlist_sse_events(
    request: Request,
    playlist_id: int,
    signals: dict[str, object] | None,
    *,
    include_catalog: bool = True,
    toast_msg: str | None = None,
    toast_kind: str = "success",
) -> list[DatastarEvent]:
    db = _get_db(request)
    items_page = _playlist_items_data(db, playlist_id, request, signals)
    events: list[DatastarEvent] = [
        SSE.patch_elements(str(render_playlist_items_panel(playlist_id, items_page)))
    ]
    if include_catalog:
        cat_query = extract_catalog_query(
            request,
            signals,
            search_key="plSearch",
            letter_key="plLetter",
            sort_key="plSort",
            page_key="plPage",
            hide_added_key="plHideAdded",
        )
        page_data, media_ids, total_cast = _playlist_catalog_data(db, playlist_id, cat_query)
        events.append(
            SSE.patch_elements(
                str(
                    render_playlist_catalog_panel(
                        playlist_id,
                        page_data,
                        media_ids,
                        active_letter=cat_query.letter,
                        total_cast_videos=total_cast,
                    )
                )
            )
        )
    if toast_msg:
        events.append(SSE.patch_elements(str(render_toast(toast_msg, kind=toast_kind))))
    return events


def _require_cast_video_for_playlist(db: Database, playlist_id: int, media_id: int) -> MediaFile:
    if db.get_playlist(playlist_id) is None:
        raise HTTPException(status_code=404, detail="Playlist no encontrada")
    media = db.get_media_by_id(media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Medio no encontrado")
    if media.stage != "cast":
        raise HTTPException(status_code=403, detail="No se pueden añadir archivos raw/ a playlists")
    return media


@router.get("/playlists/{playlist_id}", response_class=HTMLResponse)
def desktop_playlist_editor(request: Request, playlist_id: int, saved: str = "") -> HTMLResponse:
    db = _get_db(request)
    playlist = db.get_playlist(playlist_id)
    if playlist is None:
        raise HTTPException(status_code=404, detail="Playlist no encontrada")
    items_page = paginate_playlist_items(
        db.get_playlist_items(playlist_id), page_size=DESKTOP_PAGE_SIZE
    )
    init_query = CatalogQuery(search="", filter_val="all", letter="", sort="title_asc", page=1)
    catalog_page, playlist_media_ids, total_cast = _playlist_catalog_data(
        db, playlist_id, init_query
    )
    signals_json, content = render_playlist_editor_page(
        playlist=playlist,
        items_page=items_page,
        catalog_page=catalog_page,
        playlist_media_ids=playlist_media_ids,
        total_cast_videos=total_cast,
        saved=saved == "1",
    )
    return _render_shell_response(
        request,
        title=f"Playlist: {playlist.name}",
        active_tab="playlists",
        current_path=f"/playlists/{playlist_id}",
        content=content,
        body_signals=signals_json,
    )


@router.get("/playlists/{playlist_id}/catalog")
def desktop_playlist_catalog(
    request: Request,
    playlist_id: int,
    signals: ReadSignals,
) -> DatastarResponse:
    db = _get_db(request)
    if db.get_playlist(playlist_id) is None:
        raise HTTPException(status_code=404, detail="Playlist no encontrada")
    query = extract_catalog_query(
        request,
        _read_optional_dict(signals),
        search_key="plSearch",
        letter_key="plLetter",
        sort_key="plSort",
        page_key="plPage",
        hide_added_key="plHideAdded",
    )
    page_data, media_ids, total_cast = _playlist_catalog_data(db, playlist_id, query)
    html = render_playlist_catalog_panel(
        playlist_id,
        page_data,
        media_ids,
        active_letter=query.letter,
        total_cast_videos=total_cast,
    )
    return DatastarResponse(SSE.patch_elements(str(html)))


@router.get("/playlists/{playlist_id}/items-list")
def desktop_playlist_items_list(
    request: Request,
    playlist_id: int,
    signals: ReadSignals,
) -> DatastarResponse:
    db = _get_db(request)
    if db.get_playlist(playlist_id) is None:
        raise HTTPException(status_code=404, detail="Playlist no encontrada")
    items_page = _playlist_items_data(db, playlist_id, request, _read_optional_dict(signals))
    return DatastarResponse(
        SSE.patch_elements(str(render_playlist_items_panel(playlist_id, items_page)))
    )


@router.post("/playlists/{playlist_id}")
def update_playlist(
    request: Request,
    playlist_id: int,
    name: str = Form(...),
    shuffle: str | None = Form(None),
    loop: str | None = Form(None),
) -> RedirectResponse:
    db = _get_db(request)
    try:
        updated = db.update_playlist(
            playlist_id,
            name=name,
            shuffle=shuffle == "1",
            loop=loop == "1",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Playlist no encontrada")
    return RedirectResponse(url=f"/playlists/{playlist_id}?saved=1", status_code=303)


@router.post("/playlists/{playlist_id}/delete")
def delete_playlist(request: Request, playlist_id: int) -> RedirectResponse:
    _get_db(request).delete_playlist(playlist_id)
    return RedirectResponse(url="/playlists", status_code=303)


@router.post("/playlists/{playlist_id}/items")
def add_playlist_item(
    request: Request,
    playlist_id: int,
    media_id: int = Form(...),
) -> Response:
    db = _get_db(request)
    media = _require_cast_video_for_playlist(db, playlist_id, media_id)
    db.add_playlist_item(playlist_id, media.id)
    if _is_datastar_request(request):
        return DatastarResponse(
            _playlist_sse_events(request, playlist_id, None, toast_msg=f"Añadido: {media.title}")
        )
    return RedirectResponse(url=f"/playlists/{playlist_id}", status_code=303)


@router.post("/playlists/{playlist_id}/items/add/{media_id}")
def add_playlist_item_sse(
    request: Request,
    playlist_id: int,
    media_id: int,
    signals: ReadSignals,
) -> DatastarResponse:
    db = _get_db(request)
    media = _require_cast_video_for_playlist(db, playlist_id, media_id)
    db.add_playlist_item(playlist_id, media.id)
    return DatastarResponse(
        _playlist_sse_events(
            request,
            playlist_id,
            _read_optional_dict(signals),
            toast_msg=f"Añadido: {media.title}",
        )
    )


@router.post("/playlists/{playlist_id}/items/bulk-add")
def bulk_add_playlist_items(
    request: Request,
    playlist_id: int,
    signals: ReadSignals,
    scope: str = "filtered",
) -> DatastarResponse:
    db = _get_db(request)
    if db.get_playlist(playlist_id) is None:
        raise HTTPException(status_code=404, detail="Playlist no encontrada")
    sig_dict = _read_optional_dict(signals)
    query = extract_catalog_query(
        request,
        sig_dict,
        search_key="plSearch",
        letter_key="plLetter",
        sort_key="plSort",
        page_key="plPage",
        hide_added_key="plHideAdded",
    )
    if scope == "all":
        media_ids = db.list_media_ids(stage="cast", media_type="video", sort=query.sort)
    else:
        media_ids = db.list_media_ids(
            stage="cast",
            media_type="video",
            search=query.search or None,
            letter=query.letter or None,
            sort=query.sort,
        )
    added = db.add_playlist_items_bulk(playlist_id, media_ids, skip_duplicates=True)
    msg = f"Añadidos {added} vídeos" if added > 0 else "Todos ya estaban en la lista"
    kind = "success" if added > 0 else "info"
    return DatastarResponse(
        _playlist_sse_events(request, playlist_id, sig_dict, toast_msg=msg, toast_kind=kind)
    )


@router.post("/playlists/{playlist_id}/items/clear")
def clear_playlist_items(
    request: Request,
    playlist_id: int,
    signals: ReadSignals,
) -> DatastarResponse:
    db = _get_db(request)
    if db.get_playlist(playlist_id) is None:
        raise HTTPException(status_code=404, detail="Playlist no encontrada")
    db.clear_playlist_items(playlist_id)
    return DatastarResponse(
        _playlist_sse_events(
            request,
            playlist_id,
            _read_optional_dict(signals),
            toast_msg="Playlist vaciada",
            toast_kind="info",
        )
    )


@router.post("/playlists/{playlist_id}/items/{item_id}/move-top")
def move_playlist_item_top(
    request: Request,
    playlist_id: int,
    item_id: int,
    signals: ReadSignals,
) -> DatastarResponse:
    _get_db(request).move_playlist_item_to_top(playlist_id, item_id)
    return DatastarResponse(
        _playlist_sse_events(
            request,
            playlist_id,
            _read_optional_dict(signals),
            include_catalog=False,
            toast_msg="Movido al principio",
        )
    )


@router.post("/playlists/{playlist_id}/items/{item_id}/remove")
def remove_playlist_item(
    request: Request,
    playlist_id: int,
    item_id: int,
    signals: ReadSignals,
) -> Response:
    _get_db(request).remove_playlist_item(playlist_id, item_id)
    if _is_datastar_request(request):
        return DatastarResponse(
            _playlist_sse_events(
                request,
                playlist_id,
                _read_optional_dict(signals),
                toast_msg="Vídeo quitado de la playlist",
                toast_kind="info",
            )
        )
    return RedirectResponse(url=f"/playlists/{playlist_id}", status_code=303)


@router.post("/playlists/{playlist_id}/items/{item_id}/move")
def move_playlist_item(
    request: Request,
    playlist_id: int,
    item_id: int,
    signals: ReadSignals,
    direction: int = 0,
) -> Response:
    _get_db(request).move_playlist_item(playlist_id, item_id, direction)
    if _is_datastar_request(request):
        return DatastarResponse(
            _playlist_sse_events(
                request,
                playlist_id,
                _read_optional_dict(signals),
                include_catalog=False,
            )
        )
    return RedirectResponse(url=f"/playlists/{playlist_id}", status_code=303)


@router.post("/playlists/{playlist_id}/activate")
async def activate_playlist(request: Request, playlist_id: int) -> DatastarResponse:
    player = _get_player(request)
    try:
        await player.activate_playlist(playlist_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    events = _player_and_queue_events(request)
    events.append(SSE.patch_elements(str(render_toast("Playlist activada en sala"))))
    return DatastarResponse(events)


@router.get("/library", response_class=HTMLResponse)
def desktop_library(request: Request, uploaded: str = "") -> HTMLResponse:
    db = _get_db(request)
    settings = db.get_settings()
    upload_msg = f"Archivo subido correctamente: {uploaded}" if uploaded else ""
    page_data = db.list_media_page(sort="title_asc", page=1, page_size=DESKTOP_PAGE_SIZE)
    signals_json, content = render_library_page(
        page_data=page_data,
        raw_items=db.list_media(stage="raw"),
        counts=db.get_media_counts(),
        media_root=_media_root_for(settings),
        jobs=db.list_conversion_jobs(),
        active_job=db.get_active_conversion_job(),
        auto_process_default=settings.get("converter_auto_process", "0") == "1",
        default_image_duration=settings.get("ads_image_duration_sec", "10"),
        upload_message=upload_msg,
    )
    return _render_shell_response(
        request,
        title="Biblioteca y Conversor",
        active_tab="library",
        current_path="/library",
        content=content,
        body_signals=signals_json,
    )


async def _handle_media_upload(
    request: Request,
    *,
    file: UploadFile,
    target_type: str,
    auto_process: str | None,
    image_duration_sec: str,
) -> Path:
    if target_type not in {"video", "ad"}:
        raise HTTPException(
            status_code=422,
            detail="Debes seleccionar un destino obligatorio: 'video' o 'ad'.",
        )
    try:
        custom_duration = validate_optional_image_duration(image_duration_sec)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    db = _get_db(request)
    settings = db.get_settings()
    ensure_media_directories(settings)
    folder_key = "ads_raw_folder" if target_type == "ad" else "videos_raw_folder"
    try:
        saved_path = await save_upload_streaming(
            file,
            target_dir=Path(settings[folder_key]),
            allow_images=(target_type == "ad"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    await scan_all(db)
    media = db.get_media_by_filepath(str(saved_path.resolve()))
    if media is not None and is_image_file(saved_path) and custom_duration is not None:
        media = db.update_media_duration(media.id, float(custom_duration))
    if (
        auto_process == "1"
        and media is not None
        and media.stage == "raw"
        and media.format_status != "error"
    ):
        _get_converter(request).enqueue_media(media.id)
    broadcast_converter_state(request.app)
    return saved_path


@router.post("/library/upload")
async def desktop_library_upload(
    request: Request,
    file: Annotated[UploadFile, File()],
    target_type: str = Form(""),
    auto_process: str | None = Form(None),
    image_duration_sec: str = Form(""),
) -> RedirectResponse:
    saved_path = await _handle_media_upload(
        request,
        file=file,
        target_type=target_type,
        auto_process=auto_process,
        image_duration_sec=image_duration_sec,
    )
    return RedirectResponse(url=f"/library?uploaded={quote(saved_path.name)}", status_code=303)


@router.post("/ads/upload")
async def desktop_ads_upload(
    request: Request,
    file: Annotated[UploadFile, File()],
    auto_process: str | None = Form(None),
    image_duration_sec: str = Form(""),
) -> RedirectResponse:
    saved_path = await _handle_media_upload(
        request,
        file=file,
        target_type="ad",
        auto_process=auto_process,
        image_duration_sec=image_duration_sec,
    )
    return RedirectResponse(url=f"/ads?uploaded={quote(saved_path.name)}", status_code=303)


@router.post("/converter/media/{media_id}/duration")
def desktop_converter_image_duration(
    request: Request,
    media_id: int,
    seconds: int | None = None,
    delta: int | None = None,
) -> DatastarResponse:
    try:
        updated = _get_converter(request).update_raw_image_duration(
            media_id,
            seconds=seconds,
            delta=delta,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    dur_label = int(round(updated.duration_sec or 0))
    events = _converter_panel_events(request)
    events.append(SSE.patch_elements(str(render_toast(f"Duración ajustada a {dur_label}s"))))
    return DatastarResponse(events)


@router.post("/converter/process/{media_id}")
def desktop_converter_process(request: Request, media_id: int) -> DatastarResponse:
    try:
        _get_converter(request).enqueue_media(media_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return DatastarResponse(_converter_panel_events(request))


@router.post("/converter/process-all")
def desktop_converter_process_all(request: Request) -> DatastarResponse:
    _get_converter(request).enqueue_all_raw()
    return DatastarResponse(_converter_panel_events(request))


@router.post("/converter/jobs/{job_id}/cancel")
async def desktop_converter_cancel(request: Request, job_id: int) -> DatastarResponse:
    await _get_converter(request).cancel_job(job_id)
    return DatastarResponse(_converter_panel_events(request))


@router.post("/settings/converter")
def save_converter_settings(
    request: Request,
    converter_max_height: str = Form("1080"),
    converter_crf: str = Form("23"),
    converter_audio_bitrate: str = Form("192k"),
    converter_threads: str = Form("0"),
    raw_post_action: str = Form("move_to_backup"),
    converter_auto_process: str | None = Form(None),
    ads_image_duration_sec: str = Form("10"),
) -> RedirectResponse:
    if converter_max_height not in {"720", "1080"}:
        raise HTTPException(status_code=422, detail="Resolución máxima inválida")
    if converter_audio_bitrate not in {"128k", "192k", "256k"}:
        raise HTTPException(status_code=422, detail="Bitrate de audio inválido")
    if raw_post_action not in {"move_to_backup", "delete"}:
        raise HTTPException(status_code=422, detail="Acción post-procesado inválida")
    crf = _validate_int_range(converter_crf, low=16, high=35, label="CRF")
    threads = _validate_int_range(converter_threads, low=0, high=64, label="Hilos")
    image_duration = _validate_int_range(
        ads_image_duration_sec,
        low=1,
        high=300,
        label="Duración de imagen",
    )
    _get_db(request).set_settings(
        {
            "converter_max_height": converter_max_height,
            "converter_crf": str(crf),
            "converter_audio_bitrate": converter_audio_bitrate,
            "converter_threads": str(threads),
            "raw_post_action": raw_post_action,
            "converter_auto_process": "1" if converter_auto_process == "1" else "0",
            "ads_image_duration_sec": str(image_duration),
        }
    )
    return RedirectResponse(url="/settings?saved=1", status_code=303)


def _query_ads_pool(
    db: Database,
    request: Request,
    signals: dict[str, object] | None,
    *,
    search_key: str = "adSearch",
    status_key: str = "adStatusFilter",
    priority_key: str = "adPriorityFilter",
) -> tuple[list[MediaFile], int, int, int]:
    all_ads = db.list_media(stage="cast", media_type="ad")
    total_count = len(all_ads)
    active_count = sum(1 for ad in all_ads if ad.active)
    total_weight = sum(ad.ad_priority for ad in all_ads if ad.active)

    raw_search = _read_signal_or_param(request, signals, search_key, "search")
    raw_status = _read_signal_or_param(request, signals, status_key, "status")
    raw_prio = _read_signal_or_param(request, signals, priority_key, "priority")

    search = str(raw_search).strip() if raw_search is not None else ""
    status = str(raw_status or "all").strip().lower()
    active_filter: bool | None = (
        True if status == "active" else (False if status == "inactive" else None)
    )
    prio_str = str(raw_prio or "0").strip()
    priority_filter = int(prio_str) if prio_str in {"1", "2", "3"} else None

    filtered = db.list_media_page(
        stage="cast",
        media_type="ad",
        active=active_filter,
        ad_priority=priority_filter,
        search=search or None,
        sort="title_asc",
        page=1,
        page_size=200,
    ).items
    return filtered, total_count, active_count, total_weight


def _read_signal_or_param(
    request: Request,
    signals: dict[str, object] | None,
    key: str,
    fallback: str,
) -> object | None:
    if isinstance(signals, dict) and key in signals and signals[key] is not None:
        return signals[key]
    val = request.query_params.get(key)
    return val if val is not None else request.query_params.get(fallback)


@router.get("/ads", response_class=HTMLResponse)
def desktop_ads(request: Request, saved: str = "", uploaded: str = "") -> HTMLResponse:
    db = _get_db(request)
    upload_msg = f"Anuncio subido correctamente: {uploaded}" if uploaded else ""
    signals_json, content = render_ads_page(
        cast_ads=db.list_media(stage="cast", media_type="ad"),
        settings=db.get_settings(),
        state=db.get_player_state(),
        saved=saved == "1",
        upload_message=upload_msg,
    )
    return _render_shell_response(
        request,
        title="Anuncios",
        active_tab="ads",
        current_path="/ads",
        content=content,
        body_signals=signals_json,
    )


@router.get("/ads/pool")
def desktop_ads_pool(request: Request, signals: ReadSignals) -> DatastarResponse:
    filtered, total_count, active_count, total_weight = _query_ads_pool(
        _get_db(request),
        request,
        _read_optional_dict(signals),
    )
    html = render_ads_pool(
        filtered,
        total_count=total_count,
        active_count=active_count,
        total_weight=total_weight,
    )
    return DatastarResponse(SSE.patch_elements(str(html)))


@router.post("/ads/bulk-toggle")
def bulk_toggle_ads(
    request: Request,
    signals: ReadSignals,
    active: int = 1,
) -> DatastarResponse:
    db = _get_db(request)
    enable = active == 1
    db.set_all_cast_ads_active(enable)
    broadcast_ads_state(request.app)
    filtered, total_count, active_count, total_weight = _query_ads_pool(
        db,
        request,
        _read_optional_dict(signals),
    )
    msg = "Todos los anuncios activados" if enable else "Todos los anuncios desactivados"
    return DatastarResponse(
        [
            SSE.patch_elements(
                str(
                    render_ads_pool(
                        filtered,
                        total_count=total_count,
                        active_count=active_count,
                        total_weight=total_weight,
                    )
                )
            ),
            SSE.patch_elements(str(render_toast(msg, kind="success" if enable else "info"))),
        ]
    )


@router.post("/ads/settings")
def save_ads_settings(
    request: Request,
    ads_enabled: str | None = Form(None),
    ads_mode: str = Form("every_n"),
    ads_every_n: str = Form("3"),
    ads_count_per_break: str = Form("1"),
    ads_interval_min: str = Form("15"),
    ads_probability: str = Form("25"),
    ads_cooldown_min: str = Form("0"),
    ads_cooldown_videos: str = Form("0"),
    ads_shuffle_bag: str | None = Form(None),
    ads_skip_short_videos_enabled: str | None = Form(None),
    ads_short_video_max_sec: str = Form("120"),
    ads_volume_adjust_enabled: str | None = Form(None),
    ads_volume_delta_pct: str = Form("-12"),
    ads_schedule_enabled: str | None = Form(None),
    ads_schedule_start: str = Form("18:00"),
    ads_schedule_end: str = Form("02:30"),
) -> RedirectResponse:
    if ads_mode not in VALID_AD_MODES:
        raise HTTPException(status_code=422, detail="Modo de anuncios inválido")
    if parse_hhmm(ads_schedule_start) is None or parse_hhmm(ads_schedule_end) is None:
        raise HTTPException(status_code=422, detail="Horario inválido (usa formato HH:MM)")

    updates = {
        "ads_enabled": "1" if ads_enabled == "1" else "0",
        "ads_mode": ads_mode,
        "ads_every_n": str(_validate_int_range(ads_every_n, low=1, high=100, label="every_n")),
        "ads_count_per_break": str(
            _validate_int_range(ads_count_per_break, low=1, high=10, label="Anuncios por pausa")
        ),
        "ads_interval_min": str(
            _validate_int_range(ads_interval_min, low=1, high=240, label="Intervalo")
        ),
        "ads_probability": str(
            _validate_int_range(ads_probability, low=0, high=100, label="Probabilidad")
        ),
        "ads_cooldown_min": str(
            _validate_int_range(ads_cooldown_min, low=0, high=240, label="Cooldown minutos")
        ),
        "ads_cooldown_videos": str(
            _validate_int_range(ads_cooldown_videos, low=0, high=100, label="Cooldown vídeos")
        ),
        "ads_shuffle_bag": "1" if ads_shuffle_bag == "1" else "0",
        "ads_skip_short_videos_enabled": "1" if ads_skip_short_videos_enabled == "1" else "0",
        "ads_short_video_max_sec": str(
            _validate_int_range(ads_short_video_max_sec, low=0, high=3600, label="Umbral corto")
        ),
        "ads_volume_adjust_enabled": "1" if ads_volume_adjust_enabled == "1" else "0",
        "ads_volume_delta_pct": str(
            _validate_int_range(ads_volume_delta_pct, low=-50, high=50, label="Delta volumen")
        ),
        "ads_schedule_enabled": "1" if ads_schedule_enabled == "1" else "0",
        "ads_schedule_start": ads_schedule_start.strip(),
        "ads_schedule_end": ads_schedule_end.strip(),
    }
    _get_db(request).set_settings(updates)
    broadcast_ads_state(request.app)
    return RedirectResponse(url="/ads?saved=1", status_code=303)


@router.post("/ads/{media_id}/toggle")
def toggle_ad_active(
    request: Request,
    media_id: int,
    signals: ReadSignals,
) -> DatastarResponse:
    db = _get_db(request)
    media = db.get_media_by_id(media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Anuncio no encontrado")
    if media.stage != "cast" or media.media_type != "ad":
        raise HTTPException(status_code=403, detail="Solo aplica a anuncios en cast/")
    new_active = not media.active
    db.update_media_ad_options(media.id, active=new_active)
    broadcast_ads_state(request.app)
    filtered, total_count, active_count, total_weight = _query_ads_pool(
        db,
        request,
        _read_optional_dict(signals),
    )
    msg = "Anuncio activado" if new_active else "Anuncio desactivado"
    return DatastarResponse(
        [
            SSE.patch_elements(
                str(
                    render_ads_pool(
                        filtered,
                        total_count=total_count,
                        active_count=active_count,
                        total_weight=total_weight,
                    )
                )
            ),
            SSE.patch_elements(str(render_toast(msg, kind="success" if new_active else "info"))),
        ]
    )


@router.post("/ads/{media_id}/priority")
def set_ad_priority(
    request: Request,
    media_id: int,
    priority: int,
    signals: ReadSignals,
) -> DatastarResponse:
    if priority not in (1, 2, 3):
        raise HTTPException(status_code=422, detail="Prioridad debe ser 1, 2 o 3")
    db = _get_db(request)
    media = db.get_media_by_id(media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Anuncio no encontrado")
    if media.stage != "cast" or media.media_type != "ad":
        raise HTTPException(status_code=403, detail="Solo aplica a anuncios en cast/")
    db.update_media_ad_options(media.id, ad_priority=priority)
    broadcast_ads_state(request.app)
    filtered, total_count, active_count, total_weight = _query_ads_pool(
        db,
        request,
        _read_optional_dict(signals),
    )
    return DatastarResponse(
        SSE.patch_elements(
            str(
                render_ads_pool(
                    filtered,
                    total_count=total_count,
                    active_count=active_count,
                    total_weight=total_weight,
                )
            )
        )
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
    query = extract_catalog_query(
        request,
        _read_optional_dict(signals),
        valid_filters=_LIBRARY_FILTERS,
    )
    page_data = _library_media_page(db, query)
    return DatastarResponse(
        SSE.patch_elements(str(render_media_list(page_data, active_letter=query.letter)))
    )


@router.post("/library/scan")
async def desktop_library_scan(request: Request, signals: ReadSignals) -> DatastarResponse:
    db = _get_db(request)
    await scan_all(db)
    settings = db.get_settings()
    counts = db.get_media_counts()
    query = extract_catalog_query(
        request,
        _read_optional_dict(signals),
        valid_filters=_LIBRARY_FILTERS,
    )
    page_data = _library_media_page(db, query)
    raw_items = db.list_media(stage="raw")
    active_job = db.get_active_conversion_job()
    return DatastarResponse(
        [
            SSE.patch_elements(str(render_library_stats(counts, _media_root_for(settings)))),
            SSE.patch_elements(str(render_active_job_banner(active_job))),
            SSE.patch_elements(str(render_raw_tab_count(counts["raw_total"]))),
            SSE.patch_elements(str(render_media_list(page_data, active_letter=query.letter))),
            SSE.patch_elements(
                str(
                    render_converter_panel(
                        raw_items,
                        jobs=db.list_conversion_jobs(),
                        active_job=active_job,
                    )
                )
            ),
            SSE.patch_elements(str(render_toast("Biblioteca sincronizada"))),
        ]
    )


# ------------------------------------------------------------------
# Control de reproducción y cola persistida
# ------------------------------------------------------------------


@router.post("/player/play/{media_id}")
async def player_play_media(request: Request, media_id: int) -> DatastarResponse:
    try:
        media = await _get_player(request).play_media_now(media_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    events = _player_and_queue_events(request)
    events.append(SSE.patch_elements(str(render_toast(f"Reproduciendo: {media.title}"))))
    return DatastarResponse(events)


@router.post("/player/next")
async def player_next(request: Request) -> DatastarResponse:
    try:
        await _get_player(request).skip_next()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DatastarResponse(_player_and_queue_events(request))


@router.post("/player/inject-ad")
def player_inject_ad(request: Request, ad_id: int | None = None) -> DatastarResponse:
    try:
        item = _get_player(request).inject_ad_now(ad_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return DatastarResponse(
        [
            _queue_only_event(request),
            SSE.patch_elements(str(render_toast(f"Anuncio inyectado: {item.media.title}"))),
        ]
    )


@router.post("/player/toggle-pause")
async def player_toggle_pause(request: Request) -> DatastarResponse:
    try:
        await _get_player(request).toggle_pause()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DatastarResponse(_player_and_queue_events(request))


@router.post("/player/stop")
async def player_stop(request: Request) -> DatastarResponse:
    await _get_player(request).stop()
    return DatastarResponse(_player_and_queue_events(request))


@router.post("/player/seek-delta")
async def player_seek_delta(request: Request, delta: float = 0.0) -> DatastarResponse:
    await _get_player(request).seek_delta(delta)
    cast = _get_cast(request)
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
    target = position
    if target is None and isinstance(signals, dict) and signals.get("currentTime") is not None:
        target = float(signals["currentTime"])
    if target is not None:
        await _get_player(request).seek(target)
    cast = _get_cast(request)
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
    pct = level
    if pct is None and isinstance(signals, dict) and signals.get("volumePct") is not None:
        pct = int(round(float(signals["volumePct"])))
    if pct is not None:
        await _get_player(request).set_volume(max(0, min(100, pct)) / 100.0)
    cast = _get_cast(request)
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


@router.post("/player/volume/step")
async def player_step_volume(request: Request, delta: int = 0) -> DatastarResponse:
    await _get_player(request).step_volume(delta)
    cast = _get_cast(request)
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


@router.post("/player/mute")
async def player_toggle_mute(request: Request) -> DatastarResponse:
    await _get_player(request).toggle_mute()
    cast = _get_cast(request)
    return DatastarResponse(
        SSE.patch_signals(
            build_player_signals(cast.get_media_status(), cast.get_connection_state())
        )
    )


@router.post("/queue/add/{media_id}")
def queue_add(request: Request, media_id: int) -> DatastarResponse:
    try:
        item = _get_player(request).enqueue_media(media_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return DatastarResponse(
        [
            _queue_only_event(request),
            SSE.patch_elements(str(render_toast(f"Añadido a la cola: {item.media.title}"))),
        ]
    )


@router.post("/queue/{item_id}/play")
async def queue_play(request: Request, item_id: int) -> DatastarResponse:
    try:
        await _get_player(request).play_queue_item(item_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DatastarResponse(_player_and_queue_events(request))


@router.post("/queue/{item_id}/remove")
def queue_remove(request: Request, item_id: int) -> DatastarResponse:
    _get_player(request).remove_queue_item(item_id)
    return DatastarResponse(_queue_only_event(request))


@router.post("/queue/{item_id}/move")
def queue_move(request: Request, item_id: int, direction: int = 0) -> DatastarResponse:
    _get_player(request).move_queue_item(item_id, direction)
    return DatastarResponse(_queue_only_event(request))


@router.post("/queue/{item_id}/move-next")
def queue_move_next(request: Request, item_id: int) -> DatastarResponse:
    moved = _get_player(request).move_queue_item_next(item_id)
    msg = "Movido a siguiente" if moved else "Ya es el siguiente o está en curso"
    kind = "success" if moved else "info"
    return DatastarResponse(
        [
            _queue_only_event(request),
            SSE.patch_elements(str(render_toast(msg, kind=kind))),
        ]
    )


@router.post("/queue/shuffle")
def queue_shuffle(request: Request) -> DatastarResponse:
    _get_player(request).shuffle_queue()
    return DatastarResponse(_queue_only_event(request))


@router.post("/queue/clear")
def queue_clear(request: Request) -> DatastarResponse:
    _get_player(request).clear_queue()
    return DatastarResponse(_queue_only_event(request))


# ------------------------------------------------------------------
# Chromecast y Ajustes
# ------------------------------------------------------------------


@router.post("/settings/chromecast/discover")
async def discover_chromecasts(request: Request) -> DatastarResponse:
    cast = _get_cast(request)
    settings = _get_db(request).get_settings()
    devices = await cast.discover()
    msg = f"Se encontraron {len(devices)} dispositivo(s)."
    html = render_chromecast_section(
        cast.get_connection_state(),
        devices,
        is_mock=cast.is_mock,
        saved_name=settings.get("chromecast_name", ""),
        saved_ip=settings.get("chromecast_ip", ""),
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
    await _get_player(request).cancel_saved_reconnect()
    try:
        info = await cast.connect(name=name or None, host=host or None)
    except RuntimeError as exc:
        settings = db.get_settings()
        html = render_chromecast_section(
            cast.get_connection_state(),
            cast.get_discovered_devices(),
            is_mock=cast.is_mock,
            saved_name=settings.get("chromecast_name", ""),
            saved_ip=settings.get("chromecast_ip", ""),
            message=str(exc),
        )
        return DatastarResponse(SSE.patch_elements(str(html)), status_code=503)

    db.set_settings({"chromecast_name": info.name, "chromecast_ip": info.host})
    broadcast_connection_state(request.app, cast.get_connection_state())
    topbar_html = str(render_topbar_cast_status(cast.get_connection_state()))
    section_html = str(
        render_chromecast_section(
            cast.get_connection_state(),
            cast.get_discovered_devices(),
            is_mock=cast.is_mock,
            saved_name=info.name,
            saved_ip=info.host,
            message=f"Conectado a {info.name}.",
        )
    )
    return DatastarResponse([SSE.patch_elements(topbar_html), SSE.patch_elements(section_html)])


@router.post("/settings/chromecast/disconnect")
async def disconnect_chromecast(request: Request) -> DatastarResponse:
    cast = _get_cast(request)
    settings = _get_db(request).get_settings()
    await _get_player(request).cancel_saved_reconnect()
    await cast.disconnect()
    broadcast_connection_state(request.app, cast.get_connection_state())
    topbar_html = str(render_topbar_cast_status(cast.get_connection_state()))
    section_html = str(
        render_chromecast_section(
            cast.get_connection_state(),
            cast.get_discovered_devices(),
            is_mock=cast.is_mock,
            saved_name=settings.get("chromecast_name", ""),
            saved_ip=settings.get("chromecast_ip", ""),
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
