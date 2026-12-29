"""Vista móvil Mando, Cola en Ventana y Catálogo Paginado (`/m` y `/m/player`)."""

from __future__ import annotations

import json
from collections.abc import Mapping

import htpy as h

from app.chromecast import ConnectionState, MediaPlaybackStatus
from app.database import MediaFile, MediaPage, PlayerStateRow, QueueItem
from app.player import describe_ad_status, project_upcoming_ads
from app.ui.catalog import (
    QUEUE_DEFAULT_WINDOW,
    SORT_OPTIONS,
    format_duration_compact,
    render_az_bar,
    render_pagination_bar,
    slice_queue_window,
)
from app.ui.desktop.player_bar import build_player_signals

_PRIORITY_LABELS: dict[int, tuple[str, str]] = {
    3: ("Alta", "m-badge-amber"),
    2: ("Media", "m-badge-cyan"),
    1: ("Baja", "m-badge-muted"),
}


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


def _first_upcoming_id(visible: list[QueueItem], current_id: int | None) -> int | None:
    if not visible:
        return None
    if current_id is not None and visible[0].id == current_id:
        return visible[1].id if len(visible) > 1 else None
    return visible[0].id


def _render_queue_item(
    item: QueueItem,
    *,
    is_current: bool,
    show_move_next: bool = False,
    compact: bool = False,
) -> h.Element:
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

    actions: list[h.Node] = [
        h.button(
            type="button",
            class_="m-btn m-btn-sm m-btn-green",
            aria_label="Reproducir desde aquí",
            **{"data-on:click": f"@post('/m/queue/{item.id}/play')"},
        )["▶"],
    ]
    if show_move_next and not compact:
        actions.append(
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                aria_label="Reproducir siguiente",
                title="Reproducir siguiente",
                **{"data-on:click": f"@post('/m/queue/{item.id}/move-next')"},
            )["⤒"]
        )
    actions.append(
        h.button(
            type="button",
            class_="m-btn m-btn-sm",
            aria_label="Quitar",
            **{"data-on:click": f"@post('/m/queue/{item.id}/remove')"},
        )["✕"]
    )
    return h.div(class_=cls, data_queue_item_id=str(item.id))[
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[item.media.title],
            h.div(class_="m-row-meta")[h.span[dur], badge],
        ],
        h.div(class_="m-actions")[actions],
    ]


def _render_mobile_played_fold(played: list[QueueItem], show_played: bool) -> h.Element:
    attrs: dict[str, object] = {"class_": "m-queue-fold"}
    if show_played:
        attrs["open"] = True
    return h.details(**attrs)[
        h.summary(class_="m-queue-fold-summary")[f"Ya reproducidos ({len(played)})"],
        h.div(class_="m-list")[
            *[_render_queue_item(it, is_current=False, compact=True) for it in played]
        ],
    ]


def _render_mobile_expand_bar(window_limit: int, remaining_count: int) -> h.Element:
    next_limit = window_limit + 50
    return h.div(class_="m-queue-expand-bar")[
        h.button(
            type="button",
            class_="m-btn m-btn-sm",
            **{"data-on:click": f"@get('/m/queue/panel?limit={next_limit}')"},
        )[f"+50 restantes ({remaining_count})"],
        h.button(
            type="button",
            class_="m-btn m-btn-sm",
            **{"data-on:click": "@get('/m/queue/panel?limit=0')"},
        )["Ver todos"],
    ]


def render_mobile_queue(
    queue: list[QueueItem],
    state: PlayerStateRow,
    settings: Mapping[str, str],
    active_ads_count: int,
    *,
    window_limit: int = QUEUE_DEFAULT_WINDOW,
    show_played: bool = False,
) -> h.Element:
    """Contenedor `#mobile-queue-panel` en ventana parcheable por SSE."""
    window = slice_queue_window(queue, state.current_queue_item_id, limit=window_limit)
    projections = project_upcoming_ads(
        queue,
        state.current_queue_item_id,
        settings,
        state,
        active_ads_count,
    )
    heading = (
        "Cola activa (0)"
        if not queue
        else f"Cola ({len(queue)} · {format_duration_compact(window.remaining_duration_sec)})"
    )
    first_upcoming_id = _first_upcoming_id(window.visible, state.current_queue_item_id)
    rows: list[h.Node] = []
    for item in window.visible:
        is_current = item.id == state.current_queue_item_id
        can_move_next = not is_current and item.id != first_upcoming_id
        rows.append(_render_queue_item(item, is_current=is_current, show_move_next=can_move_next))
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
            h.span(class_="m-card-title")[heading],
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
        _render_mobile_played_fold(window.played, show_played) if window.played else None,
        h.div(class_="m-empty")["La cola está vacía."]
        if not rows
        else h.div(class_="m-list")[*rows],
        (
            _render_mobile_expand_bar(window_limit, window.remaining_count)
            if window.remaining_count > 0 and window_limit > 0
            else None
        ),
    ]


def _render_mobile_catalog_row(video: MediaFile) -> h.Element:
    return h.div(class_="m-row", data_media_id=str(video.id))[
        _thumb(video, "m-mini-thumb"),
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[video.title],
            h.span(class_="m-row-meta")[_fmt_time(video.duration_sec or 0.0)],
        ],
        h.div(class_="m-actions")[
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                **{"data-on:click": f"@post('/m/queue/add/{video.id}')"},
            )["+ Cola"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-green",
                **{"data-on:click": f"@post('/m/player/play/{video.id}')"},
            )["▶"],
        ],
    ]


def render_mobile_player_catalog(
    page_data: MediaPage,
    *,
    active_letter: str = "",
) -> h.Element:
    """Contenedor `#mobile-player-catalog` parcheable vía SSE (sin inputs dentro)."""
    return h.div(id="mobile-player-catalog")[
        render_az_bar(
            active_letter=active_letter,
            available_letters=page_data.available_letters,
            letter_signal="mLetter",
            page_signal="mPage",
            endpoint="/m/player/catalog",
            mobile=True,
        ),
        (
            h.div(class_="m-empty")["No hay vídeos que coincidan con el filtro."]
            if not page_data.items
            else h.div(class_="m-list")[*[_render_mobile_catalog_row(v) for v in page_data.items]]
        ),
        render_pagination_bar(
            page=page_data.page,
            total_pages=page_data.total_pages,
            total=page_data.total,
            page_size=page_data.page_size,
            page_signal="mPage",
            endpoint="/m/player/catalog",
            mobile=True,
        ),
    ]


def _render_mobile_ad_picker_row(ad: MediaFile) -> h.Element:
    prio_label, prio_cls = _PRIORITY_LABELS.get(ad.ad_priority, ("Media", "m-badge-cyan"))
    status_label = "Activo" if ad.active else "Inactivo"
    status_cls = "m-badge m-badge-ok" if ad.active else "m-badge"
    dur = _fmt_time(ad.duration_sec or 0.0)
    return h.div(class_="m-row", data_ad_id=str(ad.id))[
        _thumb(ad, "m-mini-thumb"),
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[ad.title],
            h.div(class_="m-row-meta")[
                h.span[dur],
                h.span(class_=f"m-badge {prio_cls}")[prio_label],
                h.span(class_=status_cls)[status_label],
            ],
        ],
        h.button(
            type="button",
            class_="m-btn m-btn-sm m-btn-amber",
            **{
                "data-on:click": (
                    f"$mAdPickerOpen = false; @post('/m/player/inject-ad?ad_id={ad.id}')"
                )
            },
        )["★ Inyectar"],
    ]


def render_mobile_ad_picker_list(ads: list[MediaFile]) -> h.Element:
    """Contenedor `#mobile-ad-picker-list` parcheable vía SSE."""
    return h.div(id="mobile-ad-picker-list", class_="m-sheet-list")[
        (
            h.div(class_="m-empty")["No hay anuncios que coincidan."]
            if not ads
            else h.div(class_="m-list")[*[_render_mobile_ad_picker_row(ad) for ad in ads]]
        )
    ]


def _render_mobile_ad_picker_sheet(ads: list[MediaFile]) -> h.Element:
    return h.div(
        id="mobile-ad-picker",
        class_="m-sheet-backdrop",
        style="display: none;",
        **{"data-show": "$mAdPickerOpen"},
    )[
        h.div(class_="m-sheet")[
            h.div(class_="m-card-header")[
                h.span(class_="m-card-title")[f"Elegir anuncio ({len(ads)})"],
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm",
                    aria_label="Cerrar selector de anuncios",
                    **{"data-on:click": "$mAdPickerOpen = false"},
                )["✕"],
            ],
            h.input(
                id="mobile-ad-picker-search",
                type="search",
                placeholder="Buscar anuncio...",
                class_="m-input",
                data_bind="mAdPickerSearch",
                **{"data-on:input__debounce.200ms": "@get('/m/player/ads-picker')"},
            ),
            h.label(class_="m-check")[
                h.input(
                    type="checkbox",
                    data_bind="mAdPickerOnlyActive",
                    **{"data-on:change": "@get('/m/player/ads-picker')"},
                ),
                "Solo activos",
            ],
            render_mobile_ad_picker_list(ads),
        ]
    ]


def _render_mobile_volume_card(status: MediaPlaybackStatus) -> h.Element:
    return h.section(class_="m-card")[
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
    ]


def render_mobile_player_page(
    *,
    status: MediaPlaybackStatus,
    conn: ConnectionState,
    state: PlayerStateRow,
    current_media: MediaFile | None,
    queue: list[QueueItem],
    catalog_page: MediaPage,
    cast_ads: list[MediaFile],
    active_ads_count: int,
    settings: Mapping[str, str],
) -> tuple[str, h.Node]:
    """Devuelve `(signals_json, content)` para `/m` y `/m/player`."""
    signals = build_player_signals(status, conn)
    signals.update(
        {
            "mPanelTab": "queue",
            "mSearch": "",
            "mLetter": "",
            "mSort": "title_asc",
            "mPage": 1,
            "mAdPickerOpen": False,
            "mAdPickerSearch": "",
            "mAdPickerOnlyActive": False,
        }
    )
    signals_json = json.dumps(signals)
    ad_status = describe_ad_status(settings, state, active_ads_count)

    content: list[h.Node] = [
        render_mobile_now_playing(status, conn, current_media, ad_status_text=ad_status),
        _render_mobile_volume_card(status),
        h.div(class_="m-ad-action-row")[
            h.button(
                type="button",
                class_="m-btn m-btn-amber",
                **{"data-on:click": "@post('/m/player/inject-ad')"},
            )["★ Anuncio aleatorio"],
            h.button(
                type="button",
                class_="m-btn",
                **{"data-on:click": "$mAdPickerOpen = true"},
            )[f"Elegir anuncio ({len(cast_ads)})"],
        ],
        h.div(class_="m-segmented", role="tablist")[
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mPanelTab == 'queue'",
                    "data-on:click": "$mPanelTab = 'queue'",
                },
            )[f"Cola ({len(queue)})"],
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mPanelTab == 'catalog'",
                    "data-on:click": "$mPanelTab = 'catalog'",
                },
            )[f"Catálogo ({catalog_page.total})"],
        ],
        h.div(**{"data-show": "$mPanelTab == 'queue'"})[
            render_mobile_queue(queue, state, settings, active_ads_count)
        ],
        h.section(
            class_="m-card",
            style="display: none;",
            **{"data-show": "$mPanelTab == 'catalog'"},
        )[
            h.div(class_="m-catalog-toolbar")[
                h.input(
                    id="mobile-catalog-search",
                    type="search",
                    placeholder="Buscar vídeo en cast/...",
                    class_="m-input",
                    data_bind="mSearch",
                    **{"data-on:input__debounce.200ms": ("$mPage = 1; @get('/m/player/catalog')")},
                ),
                h.select(
                    class_="m-select",
                    aria_label="Ordenar catálogo",
                    data_bind="mSort",
                    **{"data-on:change": "$mPage = 1; @get('/m/player/catalog')"},
                )[
                    *[
                        h.option(value=val, selected=(val == "title_asc"))[label]
                        for val, label in SORT_OPTIONS
                    ]
                ],
            ],
            render_mobile_player_catalog(catalog_page),
        ],
        _render_mobile_ad_picker_sheet(cast_ads),
    ]
    return signals_json, content
