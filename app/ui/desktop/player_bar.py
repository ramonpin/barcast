"""Panel principal (`/`) con reproductor en vivo, cola persistida y anuncios."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import htpy as h

from app.chromecast import ConnectionState, MediaPlaybackStatus
from app.database import MediaFile, PlayerStateRow, QueueItem
from app.player import describe_ad_status, project_upcoming_ads


def _fmt_time(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def build_player_signals(
    status: MediaPlaybackStatus,
    conn: ConnectionState,
) -> dict[str, Any]:
    """Genera las señales ligeras de telemetría (sin incluir `qrOpen`)."""
    duration = max(0.0, float(status.duration))
    current = max(0.0, min(duration, float(status.current_time))) if duration > 0 else 0.0
    progress_pct = round((current / duration) * 100.0, 1) if duration > 0 else 0.0
    return {
        "playerState": status.player_state,
        "currentTime": round(current, 1),
        "duration": round(duration, 1),
        "progressPct": progress_pct,
        "timeLabel": _fmt_time(current),
        "durationLabel": _fmt_time(duration),
        "volumePct": int(round(status.volume_level * 100)),
        "muted": bool(status.volume_muted),
        "castConnected": conn.status == "CONNECTED",
    }


def _render_thumb(media: MediaFile | None, css_class: str) -> h.Node:
    if media is not None and media.thumbnail_path:
        return h.img(src=f"/thumbs/{media.id}", alt="", class_=css_class, loading="lazy")
    return h.div(class_=f"{css_class} thumb-placeholder")["▶"]


def render_now_playing_card(
    status: MediaPlaybackStatus,
    conn: ConnectionState,
    current_media: MediaFile | None,
    *,
    ad_status_text: str = "",
) -> h.Element:
    """Tarjeta discreta `#now-playing-card` parcheable por SSE."""
    title = (
        current_media.title
        if current_media is not None
        else (status.title or "Nada en reproducción")
    )
    is_playing = status.player_state == "PLAYING"
    is_paused = status.player_state == "PAUSED"
    pause_label = "Pausa" if is_playing else ("Reanudar" if is_paused else "Reproducir")
    meta_text = (
        f"Chromecast: {conn.device_name}"
        if conn.status == "CONNECTED"
        else "Sin Chromecast conectado — configura uno en Ajustes"
    )
    state_cls = (
        "badge badge-ready"
        if is_playing
        else ("badge badge-remux" if is_paused else "badge badge-stage")
    )

    return h.section(class_="card now-playing-card", id="now-playing-card")[
        h.div(class_="card-header-row")[
            h.h3(class_="card-title")["Reproduciendo ahora en Chromecast"],
            h.div(class_="header-actions")[
                h.span(class_="badge badge-raw")[ad_status_text] if ad_status_text else None,
                h.span(class_=state_cls)[status.player_state],
            ],
        ],
        h.div(class_="now-playing-body")[
            _render_thumb(current_media, "now-playing-thumb"),
            h.div(class_="now-playing-info")[
                h.div(class_="now-playing-title")[title],
                h.div(class_="now-playing-meta")[meta_text],
                h.div(class_="progress-row")[
                    h.div(class_="progress-track")[
                        h.div(
                            class_="progress-fill",
                            **{"data-attr:style": "'width: ' + $progressPct + '%'"},
                        )
                    ],
                    h.div(class_="progress-times")[
                        h.span(**{"data-text": "$timeLabel"})[_fmt_time(status.current_time)],
                        " / ",
                        h.span(**{"data-text": "$durationLabel"})[_fmt_time(status.duration)],
                    ],
                ],
                h.div(class_="transport-row")[
                    h.button(
                        type="button",
                        class_="btn",
                        **{"data-on:click": "@post('/player/seek-delta?delta=-15')"},
                    )["-15s"],
                    h.button(
                        type="button",
                        class_="btn btn-primary",
                        **{"data-on:click": "@post('/player/toggle-pause')"},
                    )[pause_label],
                    h.button(
                        type="button",
                        class_="btn",
                        **{"data-on:click": "@post('/player/seek-delta?delta=15')"},
                    )["+15s"],
                    h.button(
                        type="button",
                        class_="btn",
                        **{"data-on:click": "@post('/player/next')"},
                    )["Saltar"],
                    h.button(
                        type="button",
                        class_="btn",
                        **{"data-on:click": "@post('/player/stop')"},
                    )["Detener"],
                    h.button(
                        type="button",
                        class_="btn btn-amber",
                        **{"data-on:click": "@post('/player/inject-ad')"},
                    )["Inyectar anuncio ahora"],
                ],
                h.div(class_="volume-row")[
                    h.button(
                        type="button",
                        class_="icon-btn",
                        aria_label="Bajar volumen",
                        **{"data-on:click": "@post('/player/volume/step?delta=-5')"},
                    )["−"],
                    h.input(
                        type="range",
                        min="0",
                        max="100",
                        step="1",
                        value=str(int(round(status.volume_level * 100))),
                        class_="volume-slider",
                        aria_label="Volumen del Chromecast",
                        data_bind="volumePct",
                        **{"data-on:change": "@post('/player/volume')"},
                    ),
                    h.span(class_="volume-label", **{"data-text": "$volumePct + '%'"})[
                        f"{int(round(status.volume_level * 100))}%"
                    ],
                    h.button(
                        type="button",
                        class_="icon-btn",
                        aria_label="Subir volumen",
                        **{"data-on:click": "@post('/player/volume/step?delta=5')"},
                    )["+"],
                    h.button(
                        type="button",
                        class_="btn btn-amber" if status.volume_muted else "btn",
                        **{
                            "data-class:btn-amber": "$muted",
                            "data-on:click": "@post('/player/mute')",
                        },
                    )["Silenciar"],
                ],
            ],
        ],
    ]


def _render_queue_row(item: QueueItem, is_current: bool) -> h.Element:
    is_ad = item.source == "ad_manual" or item.media.media_type == "ad"
    row_cls = "queue-row queue-row-ad" if is_ad else "queue-row"
    if is_current:
        row_cls += " is-current"
    dur = _fmt_time(item.media.duration_sec) if item.media.duration_sec is not None else "—"
    badge: h.Node = None
    if is_current:
        badge = h.span(class_="badge badge-ready")["REPRODUCIENDO"]
    elif item.source == "ad_manual":
        badge = h.span(class_="badge badge-convert")["ANUNCIO MANUAL"]

    return h.div(class_=row_cls, data_queue_item_id=str(item.id))[
        h.div(class_="queue-row-main")[
            h.span(class_="media-title")[item.media.title],
            h.div(class_="media-meta")[h.span[dur], badge],
        ],
        h.div(class_="queue-row-actions")[
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Reproducir desde aquí",
                title="Reproducir desde aquí",
                **{"data-on:click": f"@post('/queue/{item.id}/play')"},
            )["▶"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Subir en cola",
                **{"data-on:click": f"@post('/queue/{item.id}/move?direction=-1')"},
            )["↑"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Bajar en cola",
                **{"data-on:click": f"@post('/queue/{item.id}/move?direction=1')"},
            )["↓"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Quitar de la cola",
                **{"data-on:click": f"@post('/queue/{item.id}/remove')"},
            )["✕"],
        ],
    ]


def _render_projected_ad_row(count: int) -> h.Element:
    label = f"★ ANUNCIO PROYECTADO ({count}x)" if count > 1 else "★ ANUNCIO PROYECTADO"
    return h.div(class_="queue-row queue-row-projected")[
        h.span(class_="media-title")[label],
        h.span(class_="badge badge-raw")["Auto (every_n)"],
    ]


def render_queue_panel(
    queue: list[QueueItem],
    state: PlayerStateRow,
    settings: Mapping[str, str],
    active_ads_count: int,
) -> h.Element:
    """Contenedor `#queue-panel` parcheable vía SSE."""
    total_dur = sum(item.media.duration_sec or 0.0 for item in queue)
    projections = project_upcoming_ads(
        queue,
        state.current_queue_item_id,
        settings,
        state,
        active_ads_count,
    )
    ad_status = describe_ad_status(settings, state, active_ads_count)
    rows: list[h.Node] = []
    for item in queue:
        rows.append(_render_queue_row(item, item.id == state.current_queue_item_id))
        projected_count = projections.get(item.id, 0)
        if projected_count > 0:
            rows.append(_render_projected_ad_row(projected_count))

    return h.section(class_="card", id="queue-panel")[
        h.div(class_="card-header-row")[
            h.div[
                h.h3(class_="card-title")[
                    f"Cola de reproducción activa ({len(queue)} · {_fmt_time(total_dur)})"
                ],
                h.div(class_="media-meta")[h.span(class_="badge badge-raw")[ad_status]],
            ],
            h.div(class_="header-actions")[
                h.button(
                    type="button",
                    class_="btn",
                    **{"data-on:click": "@post('/queue/shuffle')"},
                )["Mezclar"],
                h.button(
                    type="button",
                    class_="btn",
                    **{"data-on:click": "@post('/queue/clear')"},
                )["Limpiar"],
            ],
        ],
        (
            h.div(class_="empty-state")[
                "La cola está vacía. Añade vídeos desde el acceso rápido o activa una playlist."
            ]
            if not rows
            else h.div(class_="quick-list")[*rows]
        ),
    ]


def _render_quick_cast_row(item: MediaFile) -> h.Element:
    type_badge = "Anuncio" if item.media_type == "ad" else "Vídeo"
    dur = _fmt_time(item.duration_sec) if item.duration_sec is not None else "—"
    return h.div(class_="quick-row", data_media_id=str(item.id))[
        _render_thumb(item, "media-thumb"),
        h.div(class_="media-main")[
            h.span(class_="media-title")[item.title],
            h.div(class_="media-meta")[
                h.span(class_="badge badge-cast")[type_badge],
                h.span[dur],
            ],
        ],
        h.div(class_="header-actions")[
            h.button(
                type="button",
                class_="btn",
                **{"data-on:click": f"@post('/queue/add/{item.id}')"},
            )["+ Cola"],
            h.button(
                type="button",
                class_="btn btn-success",
                **{"data-on:click": f"@post('/player/play/{item.id}')"},
            )["Ahora"],
        ],
    ]


def render_player_bar_page(
    *,
    status: MediaPlaybackStatus,
    conn: ConnectionState,
    state: PlayerStateRow,
    current_media: MediaFile | None,
    queue: list[QueueItem],
    cast_items: list[MediaFile],
    active_ads: list[MediaFile],
    settings: Mapping[str, str],
    mobile_url: str,
    is_mock: bool,
) -> tuple[str, h.Node]:
    """Devuelve `(body_signals_json, content)` para el Panel principal `/`."""
    signals = build_player_signals(status, conn)
    signals["qrOpen"] = False
    signals_json = json.dumps(signals)
    ad_status = describe_ad_status(settings, state, len(active_ads))

    content: list[h.Node] = [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Control de Reproducción"],
                h.p(class_="page-subtitle")[
                    "Cola persistida, máquina de estados y anuncios en caliente"
                    + (" (modo simulado)." if is_mock else ".")
                ],
            ],
            h.div(class_="header-actions")[
                h.button(
                    type="button",
                    class_="btn btn-primary",
                    **{"data-on:click": "$qrOpen = true"},
                )["QR Móvil"],
                h.a(href="/playlists", class_="btn")["Playlists"],
                h.a(href="/ads", class_="btn")["Anuncios"],
            ],
        ],
        render_now_playing_card(status, conn, current_media, ad_status_text=ad_status),
        h.div(class_="panel-grid")[
            render_queue_panel(queue, state, settings, len(active_ads)),
            h.section(class_="card")[
                h.h3(class_="card-title")[f"Acceso rápido a emisión (cast/) · {len(cast_items)}"],
                (
                    h.div(class_="empty-state")[
                        "No hay archivos en cast/. Añádelos en media/videos/cast/ o "
                        "media/anuncios/cast/ y sincroniza en Biblioteca."
                    ]
                    if not cast_items
                    else h.div(class_="quick-list")[
                        *[_render_quick_cast_row(item) for item in cast_items]
                    ]
                ),
                (
                    h.div(class_="header-actions")[
                        *[
                            h.button(
                                type="button",
                                class_="btn btn-amber",
                                **{"data-on:click": f"@post('/player/inject-ad?ad_id={ad.id}')"},
                            )[f"★ {ad.title}"]
                            for ad in active_ads[:4]
                        ]
                    ]
                    if active_ads
                    else None
                ),
            ],
        ],
        h.div(
            id="qr-modal",
            class_="qr-modal-backdrop",
            style="display: none;",
            **{"data-show": "$qrOpen"},
        )[
            h.div(class_="qr-modal")[
                h.div(class_="card-header-row")[
                    h.h3(class_="card-title")["Abrir BarCast en el móvil"],
                    h.button(
                        type="button",
                        class_="icon-btn",
                        aria_label="Cerrar QR",
                        **{"data-on:click": "$qrOpen = false"},
                    )["✕"],
                ],
                h.div(class_="qr-image-wrap")[
                    h.img(src="/qr.svg", alt="Código QR para abrir BarCast móvil"),
                ],
                h.div(class_="kv-val qr-url")[mobile_url],
                h.div(class_="info-banner")[
                    "Escanea este código desde un móvil conectado al WiFi del personal "
                    "para abrir el mando móvil en vivo."
                ],
            ]
        ],
    ]
    return signals_json, content
