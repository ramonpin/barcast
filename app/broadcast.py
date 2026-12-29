"""Helpers de difusión SSE bidireccional entre canales `desktop` y `mobile`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.chromecast import ConnectionState
from app.database import ConversionJob
from app.player import describe_ad_status
from app.ui.catalog import DESKTOP_PAGE_SIZE
from app.ui.desktop.converter_ui import build_converter_signals, render_converter_panel
from app.ui.desktop.layout import render_topbar_cast_status
from app.ui.desktop.library import (
    render_active_job_banner,
    render_library_stats,
    render_media_list,
    render_raw_tab_count,
)
from app.ui.desktop.player_bar import (
    build_player_signals,
    render_now_playing_card,
    render_queue_panel,
)
from app.ui.desktop.settings_ui import render_ads_pool, render_chromecast_section
from app.ui.mobile.ads_view import render_mobile_ads_pool
from app.ui.mobile.converter_view import render_mobile_converter_content
from app.ui.mobile.layout import render_mobile_cast_status
from app.ui.mobile.player_view import render_mobile_now_playing, render_mobile_queue
from app.ui.mobile.settings_view import render_mobile_chromecast_section

if TYPE_CHECKING:
    from fastapi import FastAPI


def broadcast_player_signals(application: FastAPI) -> None:
    """Difunde únicamente señales ligeras de telemetría (sin re-renderizar HTML)."""
    bus = application.state.event_bus
    has_desktop = bus.subscriber_count(channel="desktop", view="panel") > 0
    has_mobile = bus.subscriber_count(channel="mobile", view="player") > 0
    if not has_desktop and not has_mobile:
        return

    cast = application.state.chromecast
    signals = build_player_signals(cast.get_media_status(), cast.get_connection_state())
    if has_desktop:
        bus.publish_signals(signals, channels={"desktop"}, views={"panel"})
    if has_mobile:
        bus.publish_signals(signals, channels={"mobile"}, views={"player"})


def broadcast_player_state(application: FastAPI) -> None:
    """Difunde señales, tarjeta en reproducción y cola a `desktop` y `mobile`."""
    bus = application.state.event_bus
    has_desktop = bus.subscriber_count(channel="desktop") > 0
    has_mobile = bus.subscriber_count(channel="mobile") > 0
    if not has_desktop and not has_mobile:
        return

    db = application.state.db
    cast = application.state.chromecast
    player = application.state.player

    status = cast.get_media_status()
    conn = cast.get_connection_state()
    state = db.get_player_state()
    settings = db.get_settings()
    queue = db.list_queue()
    active_ads_count = len(db.list_active_cast_ads())
    ad_status = describe_ad_status(settings, state, active_ads_count)
    current_media = player.get_current_media()
    signals = build_player_signals(status, conn)

    if has_desktop:
        bus.publish_signals(signals, channels={"desktop"}, views={"panel"})
        bus.publish_elements(
            str(
                render_now_playing_card(
                    status,
                    conn,
                    current_media,
                    ad_status_text=ad_status,
                    active_ads_count=active_ads_count,
                )
            ),
            channels={"desktop"},
            views={"panel"},
        )
        bus.publish_elements(
            str(render_queue_panel(queue, state, settings, active_ads_count)),
            channels={"desktop"},
            views={"panel"},
        )

    if has_mobile:
        bus.publish_signals(signals, channels={"mobile"}, views={"player"})
        bus.publish_elements(
            str(render_mobile_now_playing(status, conn, current_media, ad_status_text=ad_status)),
            channels={"mobile"},
            views={"player"},
        )
        bus.publish_elements(
            str(render_mobile_queue(queue, state, settings, active_ads_count)),
            channels={"mobile"},
            views={"player"},
        )


def _broadcast_settings_cast_section(application: FastAPI, conn: ConnectionState) -> None:
    bus = application.state.event_bus
    has_desktop = bus.subscriber_count(channel="desktop", view="settings") > 0
    has_mobile = bus.subscriber_count(channel="mobile", view="settings") > 0
    if not has_desktop and not has_mobile:
        return
    settings = application.state.db.get_settings()
    saved_name = settings.get("chromecast_name", "")
    saved_ip = settings.get("chromecast_ip", "")
    cast = application.state.chromecast
    devices = cast.get_discovered_devices()
    if has_desktop:
        bus.publish_elements(
            str(
                render_chromecast_section(
                    conn,
                    devices,
                    is_mock=cast.is_mock,
                    saved_name=saved_name,
                    saved_ip=saved_ip,
                )
            ),
            channels={"desktop"},
            views={"settings"},
        )
    if has_mobile:
        bus.publish_elements(
            str(
                render_mobile_chromecast_section(
                    conn,
                    devices,
                    is_mock=cast.is_mock,
                    saved_name=saved_name,
                    saved_ip=saved_ip,
                )
            ),
            channels={"mobile"},
            views={"settings"},
        )


def broadcast_connection_state(application: FastAPI, conn: ConnectionState) -> None:
    """Difunde el estado de conexión Chromecast a las cabeceras de ambos canales."""
    bus = application.state.event_bus
    if bus.subscriber_count() == 0:
        return
    bus.publish_elements(str(render_topbar_cast_status(conn)), channels={"desktop"})
    bus.publish_elements(str(render_mobile_cast_status(conn)), channels={"mobile"})
    _broadcast_settings_cast_section(application, conn)
    if getattr(application.state, "player", None) is not None:
        broadcast_player_state(application)
    else:
        signals = build_player_signals(application.state.chromecast.get_media_status(), conn)
        bus.publish_signals(signals, channels={"desktop"}, views={"panel"})
        bus.publish_signals(signals, channels={"mobile"}, views={"player"})


def broadcast_ads_state(application: FastAPI) -> None:
    """Difunde cambios del pool/reglas de anuncios a `desktop` y `mobile`."""
    player = getattr(application.state, "player", None)
    if player is not None:
        player.request_preload_sync()
    bus = application.state.event_bus
    if bus.subscriber_count() == 0:
        return
    db = application.state.db
    cast_ads = db.list_media(stage="cast", media_type="ad")
    bus.publish_elements(str(render_ads_pool(cast_ads)), channels={"desktop"}, views={"ads"})
    bus.publish_elements(str(render_mobile_ads_pool(cast_ads)), channels={"mobile"}, views={"ads"})
    broadcast_player_state(application)


def _media_root_from_settings(settings: dict[str, str]) -> str:
    from pathlib import Path

    videos_cast = Path(settings.get("videos_cast_folder", "./media/videos/cast"))
    if videos_cast.parent.parent != videos_cast.parent:
        return str(videos_cast.parent.parent)
    return str(videos_cast.parent)


def broadcast_converter_progress(application: FastAPI, job: ConversionJob) -> None:
    """Difunde solo `patch_signals` ligeros durante el progreso de FFmpeg."""
    bus = application.state.event_bus
    if bus.subscriber_count() == 0:
        return
    signals = build_converter_signals(job)
    bus.publish_signals(signals, channels={"desktop"}, views={"library"})
    bus.publish_signals(signals, channels={"mobile"}, views={"converter"})


def broadcast_converter_state(application: FastAPI) -> None:
    """Difunde estado completo de cola FFmpeg y bandejas a escritorio y móvil."""
    bus = application.state.event_bus
    if bus.subscriber_count() == 0:
        return
    db = application.state.db
    settings = db.get_settings()
    media_root = _media_root_from_settings(settings)
    raw_items = db.list_media(stage="raw")
    jobs = db.list_conversion_jobs()
    active_job = db.get_active_conversion_job()
    signals = build_converter_signals(active_job)
    counts = db.get_media_counts()

    if bus.subscriber_count(channel="desktop", view="library") > 0:
        page_data = db.list_media_page(page=1, page_size=DESKTOP_PAGE_SIZE)
        bus.publish_signals(signals, channels={"desktop"}, views={"library"})
        bus.publish_elements(
            str(render_library_stats(counts, media_root)),
            channels={"desktop"},
            views={"library"},
        )
        bus.publish_elements(
            str(render_active_job_banner(active_job)),
            channels={"desktop"},
            views={"library"},
        )
        bus.publish_elements(
            str(render_raw_tab_count(counts["raw_total"])),
            channels={"desktop"},
            views={"library"},
        )
        bus.publish_elements(
            str(render_media_list(page_data)),
            channels={"desktop"},
            views={"library"},
        )
        bus.publish_elements(
            str(render_converter_panel(raw_items, jobs=jobs, active_job=active_job)),
            channels={"desktop"},
            views={"library"},
        )

    if bus.subscriber_count(channel="mobile", view="converter") > 0:
        bus.publish_signals(signals, channels={"mobile"}, views={"converter"})
        bus.publish_elements(
            str(
                render_mobile_converter_content(
                    raw_items,
                    counts,
                    media_root,
                    jobs=jobs,
                    active_job=active_job,
                )
            ),
            channels={"mobile"},
            views={"converter"},
        )
