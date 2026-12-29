"""Helpers de difusión SSE bidireccional entre canales `desktop` y `mobile`."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.chromecast import ConnectionState
from app.player import describe_ad_status
from app.ui.desktop.layout import render_topbar_cast_status
from app.ui.desktop.player_bar import (
    build_player_signals,
    render_now_playing_card,
    render_queue_panel,
)
from app.ui.desktop.settings_ui import render_ads_pool
from app.ui.mobile.ads_view import render_mobile_ads_pool
from app.ui.mobile.layout import render_mobile_cast_status
from app.ui.mobile.player_view import render_mobile_now_playing, render_mobile_queue

if TYPE_CHECKING:
    from fastapi import FastAPI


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
            str(render_now_playing_card(status, conn, current_media, ad_status_text=ad_status)),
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


def broadcast_connection_state(application: FastAPI, conn: ConnectionState) -> None:
    """Difunde el estado de conexión Chromecast a las cabeceras de ambos canales."""
    bus = application.state.event_bus
    if bus.subscriber_count() == 0:
        return
    signals = build_player_signals(application.state.chromecast.get_media_status(), conn)
    bus.publish_elements(str(render_topbar_cast_status(conn)), channels={"desktop"})
    bus.publish_elements(str(render_mobile_cast_status(conn)), channels={"mobile"})
    bus.publish_signals(signals, channels={"desktop"}, views={"panel"})
    bus.publish_signals(signals, channels={"mobile"}, views={"player"})


def broadcast_ads_state(application: FastAPI) -> None:
    """Difunde cambios del pool/reglas de anuncios a `desktop` y `mobile`."""
    bus = application.state.event_bus
    if bus.subscriber_count() == 0:
        return
    db = application.state.db
    cast_ads = db.list_media(stage="cast", media_type="ad")
    bus.publish_elements(str(render_ads_pool(cast_ads)), channels={"desktop"}, views={"ads"})
    bus.publish_elements(str(render_mobile_ads_pool(cast_ads)), channels={"mobile"}, views={"ads"})
    broadcast_player_state(application)
