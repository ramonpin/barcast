"""Vista móvil Mando y Cola Activa (`/m` y `/m/player`)."""

from __future__ import annotations

import json
from collections.abc import Mapping

import htpy as h

from app.chromecast import ConnectionState, MediaPlaybackStatus
from app.database import MediaFile, PlayerStateRow, QueueItem
from app.player import describe_ad_status, project_upcoming_ads
from app.ui.desktop.player_bar import build_player_signals


def _fmt_time(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def _thumb(media: MediaFile | None, css_class: str) -> h.Node:
    if media is not None and media.thumbnail_path:
        return h.img(src=f"/thumbs/{media.id}", alt="", class_=css_class, loading="lazy")
    return h.div(class_=f"{css_class} m-thumb-ph")["▶"]


def render_mobile_now_playing(
    status: MediaPlaybackStatus,
    conn: ConnectionState,
    current_media: MediaFile | None,
    *,
    ad_status_text: str = "",
) -> h.Element:
    """Tarjeta `#mobile-now-playing` parcheable por SSE."""
    title = (
        current_media.title
        if current_media is not None
        else (status.title or "Nada en reproducción")
    )
    is_playing = status.player_state == "PLAYING"
    is_paused = status.player_state == "PAUSED"
    pause_label = "Pausa" if is_playing else ("Reanudar" if is_paused else "Play")
    badge_cls = "m-badge m-badge-ok" if is_playing else "m-badge m-badge-cyan"
    meta = f"{conn.device_name}" if conn.status == "CONNECTED" else "Sin Chromecast conectado"

    return h.section(class_="m-card", id="mobile-now-playing")[
        h.div(class_="m-card-header")[
            h.span(class_="m-card-title")["Reproduciendo ahora"],
            h.span(class_=badge_cls)[status.player_state],
        ],
        h.div(class_="m-now-row")[
            _thumb(current_media, "m-now-thumb"),
            h.div(class_="m-row-main")[
                h.div(class_="m-now-title")[title],
                h.div(class_="m-now-meta")[meta],
                h.span(class_="m-badge m-badge-amber")[ad_status_text] if ad_status_text else None,
            ],
        ],
        h.div(class_="m-progress-wrap")[
            h.div(class_="m-progress-track")[
                h.div(
                    class_="m-progress-fill",
                    **{"data-attr:style": "'width: ' + $progressPct + '%'"},
                )
            ],
            h.div(class_="m-time")[
                h.span(**{"data-text": "$timeLabel"})[_fmt_time(status.current_time)],
                " / ",
                h.span(**{"data-text": "$durationLabel"})[_fmt_time(status.duration)],
            ],
        ],
        h.div(class_="m-transport-grid")[
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                **{"data-on:click": "@post('/m/player/seek-delta?delta=-15')"},
            )["-15s"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-cyan",
                **{"data-on:click": "@post('/m/player/toggle-pause')"},
            )[pause_label],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                **{"data-on:click": "@post('/m/player/seek-delta?delta=15')"},
            )["+15s"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                **{"data-on:click": "@post('/m/player/next')"},
            )["Saltar"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-danger",
                **{"data-on:click": "@post('/m/player/stop')"},
            )["Parar"],
        ],
    ]


def _render_queue_item(item: QueueItem, is_current: bool) -> h.Element:
    is_ad = item.source == "ad_manual" or item.media.media_type == "ad"
    cls = "m-row m-row-ad" if is_ad else "m-row"
    if is_current:
        cls += " is-current"
    dur = _fmt_time(item.media.duration_sec or 0.0)
    badge: h.Node = None
    if is_current:
        badge = h.span(class_="m-badge m-badge-ok")["EN VIVO"]
    elif item.source == "ad_manual":
        badge = h.span(class_="m-badge m-badge-amber")["ANUNCIO"]

    return h.div(class_=cls, data_queue_item_id=str(item.id))[
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[item.media.title],
            h.div(class_="m-row-meta")[h.span[dur], badge],
        ],
        h.div(class_="m-actions")[
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-green",
                aria_label="Reproducir desde aquí",
                **{"data-on:click": f"@post('/m/queue/{item.id}/play')"},
            )["▶"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                aria_label="Quitar",
                **{"data-on:click": f"@post('/m/queue/{item.id}/remove')"},
            )["✕"],
        ],
    ]


def render_mobile_queue(
    queue: list[QueueItem],
    state: PlayerStateRow,
    settings: Mapping[str, str],
    active_ads_count: int,
) -> h.Element:
    """Contenedor `#mobile-queue-panel` parcheable por SSE."""
    projections = project_upcoming_ads(
        queue,
        state.current_queue_item_id,
        settings,
        state,
        active_ads_count,
    )
    rows: list[h.Node] = []
    for item in queue:
        rows.append(_render_queue_item(item, item.id == state.current_queue_item_id))
        proj = projections.get(item.id, 0)
        if proj > 0:
            label = f"★ ANUNCIO PROYECTADO ({proj}x)" if proj > 1 else "★ ANUNCIO PROYECTADO"
            rows.append(
                h.div(class_="m-row m-row-projected")[
                    h.span(class_="m-row-title")[label],
                    h.span(class_="m-badge m-badge-amber")["Auto"],
                ]
            )

    return h.section(class_="m-card", id="mobile-queue-panel")[
        h.div(class_="m-card-header")[
            h.span(class_="m-card-title")[f"Cola activa ({len(queue)})"],
            h.div(class_="m-actions")[
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm",
                    **{"data-on:click": "@post('/m/queue/shuffle')"},
                )["Mezclar"],
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm",
                    **{"data-on:click": "@post('/m/queue/clear')"},
                )["Limpiar"],
            ],
        ],
        h.div(class_="m-empty")["La cola está vacía."]
        if not rows
        else h.div(class_="m-list")[*rows],
    ]


def render_mobile_player_page(
    *,
    status: MediaPlaybackStatus,
    conn: ConnectionState,
    state: PlayerStateRow,
    current_media: MediaFile | None,
    queue: list[QueueItem],
    cast_videos: list[MediaFile],
    active_ads_count: int,
    settings: Mapping[str, str],
) -> tuple[str, h.Node]:
    """Devuelve `(signals_json, content)` para `/m` y `/m/player`."""
    signals_json = json.dumps(build_player_signals(status, conn))
    ad_status = describe_ad_status(settings, state, active_ads_count)

    content: list[h.Node] = [
        render_mobile_now_playing(status, conn, current_media, ad_status_text=ad_status),
        h.section(class_="m-card")[
            h.div(class_="m-card-header")[
                h.span(class_="m-card-title")["Volumen Chromecast"],
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm m-btn-amber-outline"
                    if status.volume_muted
                    else "m-btn m-btn-sm",
                    **{
                        "data-class:m-btn-amber-outline": "$muted",
                        "data-on:click": "@post('/m/player/mute')",
                    },
                )["Silenciar"],
            ],
            h.div(class_="m-vol-row")[
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm",
                    aria_label="Bajar volumen",
                    **{"data-on:click": "@post('/m/player/volume/step?delta=-5')"},
                )["−"],
                h.input(
                    type="range",
                    min="0",
                    max="100",
                    step="1",
                    value=str(int(round(status.volume_level * 100))),
                    class_="m-slider",
                    aria_label="Volumen",
                    data_bind="volumePct",
                    **{"data-on:change": "@post('/m/player/volume')"},
                ),
                h.span(class_="m-vol-pct", **{"data-text": "$volumePct + '%'"})[
                    f"{int(round(status.volume_level * 100))}%"
                ],
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm",
                    aria_label="Subir volumen",
                    **{"data-on:click": "@post('/m/player/volume/step?delta=5')"},
                )["+"],
            ],
        ],
        h.button(
            type="button",
            class_="m-btn m-btn-amber m-btn-block",
            **{"data-on:click": "@post('/m/player/inject-ad')"},
        )["★ Inyectar anuncio (al terminar vídeo)"],
        render_mobile_queue(queue, state, settings, active_ads_count),
        h.section(class_="m-card")[
            h.span(class_="m-card-title")[f"Añadir vídeo desde cast/ ({len(cast_videos)})"],
            (
                h.div(class_="m-empty")["No hay vídeos en media/videos/cast/."]
                if not cast_videos
                else h.div(class_="m-list")[
                    *[
                        h.div(class_="m-row")[
                            _thumb(v, "m-mini-thumb"),
                            h.div(class_="m-row-main")[
                                h.span(class_="m-row-title")[v.title],
                                h.span(class_="m-row-meta")[_fmt_time(v.duration_sec or 0.0)],
                            ],
                            h.div(class_="m-actions")[
                                h.button(
                                    type="button",
                                    class_="m-btn m-btn-sm",
                                    **{"data-on:click": f"@post('/m/queue/add/{v.id}')"},
                                )["+ Cola"],
                                h.button(
                                    type="button",
                                    class_="m-btn m-btn-sm m-btn-green",
                                    **{"data-on:click": f"@post('/m/player/play/{v.id}')"},
                                )["▶"],
                            ],
                        ]
                        for v in cast_videos
                    ]
                ]
            ),
        ],
    ]
    return signals_json, content
