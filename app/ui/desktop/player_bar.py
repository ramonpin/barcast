"""Panel principal (`/`) con reproductor en vivo, cola en ventana y catálogo paginado."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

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

_PRIORITY_LABELS: dict[int, tuple[str, str]] = {
    3: ("Alta", "badge-convert"),
    2: ("Media", "badge-remux"),
    1: ("Baja", "badge-stage"),
}


def _fmt_time(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def build_player_signals(
    status: MediaPlaybackStatus,
    conn: ConnectionState,
) -> dict[str, Any]:
    """Genera las señales ligeras de telemetría (sin incluir `qrOpen` ni filtros)."""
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
    active_ads_count: int = 0,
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
                    h.button(
                        type="button",
                        class_="btn",
                        **{"data-on:click": "$adPickerOpen = true"},
                    )[f"Elegir anuncio ({active_ads_count})"],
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


def _first_upcoming_id(visible: list[QueueItem], current_id: int | None) -> int | None:
    if not visible:
        return None
    if current_id is not None and visible[0].id == current_id:
        return visible[1].id if len(visible) > 1 else None
    return visible[0].id


def _render_queue_actions(
    item_id: int,
    *,
    show_move_next: bool,
    compact: bool,
) -> h.Element:
    buttons: list[h.Node] = [
        h.button(
            type="button",
            class_="icon-btn",
            aria_label="Reproducir desde aquí",
            title="Reproducir desde aquí",
            **{"data-on:click": f"@post('/queue/{item_id}/play')"},
        )["▶"],
    ]
    if not compact:
        if show_move_next:
            buttons.append(
                h.button(
                    type="button",
                    class_="icon-btn",
                    aria_label="Reproducir siguiente",
                    title="Reproducir siguiente",
                    **{"data-on:click": f"@post('/queue/{item_id}/move-next')"},
                )["⤒"]
            )
        buttons.append(
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Subir en cola",
                **{"data-on:click": f"@post('/queue/{item_id}/move?direction=-1')"},
            )["↑"]
        )
        buttons.append(
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Bajar en cola",
                **{"data-on:click": f"@post('/queue/{item_id}/move?direction=1')"},
            )["↓"]
        )
    buttons.append(
        h.button(
            type="button",
            class_="icon-btn",
            aria_label="Quitar de la cola",
            **{"data-on:click": f"@post('/queue/{item_id}/remove')"},
        )["✕"]
    )
    return h.div(class_="queue-row-actions")[buttons]


def _render_queue_row(
    item: QueueItem,
    *,
    is_current: bool,
    show_move_next: bool = False,
    compact: bool = False,
) -> h.Element:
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
        _render_queue_actions(item.id, show_move_next=show_move_next, compact=compact),
    ]


def _render_projected_ad_row(count: int) -> h.Element:
    label = f"★ ANUNCIO PROYECTADO ({count}x)" if count > 1 else "★ ANUNCIO PROYECTADO"
    return h.div(class_="queue-row queue-row-projected")[
        h.span(class_="media-title")[label],
        h.span(class_="badge badge-raw")["Auto (every_n)"],
    ]


def _render_played_fold(played: list[QueueItem], show_played: bool) -> h.Element:
    details_attrs: dict[str, object] = {"class_": "queue-fold"}
    if show_played:
        details_attrs["open"] = True
    return h.details(**details_attrs)[
        h.summary(class_="queue-fold-summary")[f"Ya reproducidos ({len(played)})"],
        h.div(class_="queue-fold-list")[
            *[_render_queue_row(it, is_current=False, compact=True) for it in played]
        ],
    ]


def _render_queue_expand_bar(window_limit: int, remaining_count: int) -> h.Element:
    next_limit = window_limit + 50
    return h.div(class_="queue-expand-bar")[
        h.button(
            type="button",
            class_="btn",
            **{"data-on:click": f"@get('/queue/panel?limit={next_limit}')"},
        )[f"Ver +50 en cola (+{remaining_count} restantes)"],
        h.button(
            type="button",
            class_="btn",
            **{"data-on:click": "@get('/queue/panel?limit=0')"},
        )["Mostrar todos"],
    ]


def render_queue_panel(
    queue: list[QueueItem],
    state: PlayerStateRow,
    settings: Mapping[str, str],
    active_ads_count: int,
    *,
    window_limit: int = QUEUE_DEFAULT_WINDOW,
    show_played: bool = False,
) -> h.Element:
    """Contenedor `#queue-panel` en ventana parcheable vía SSE."""
    window = slice_queue_window(queue, state.current_queue_item_id, limit=window_limit)
    projections = project_upcoming_ads(
        queue,
        state.current_queue_item_id,
        settings,
        state,
        active_ads_count,
    )
    ad_status = describe_ad_status(settings, state, active_ads_count)
    heading = (
        "Cola activa (0)"
        if not queue
        else (
            f"Cola activa · {len(queue)} vídeos · "
            f"{format_duration_compact(window.remaining_duration_sec)} restantes"
        )
    )
    first_upcoming_id = _first_upcoming_id(window.visible, state.current_queue_item_id)
    rows: list[h.Node] = []
    for item in window.visible:
        is_current = item.id == state.current_queue_item_id
        can_move_next = not is_current and item.id != first_upcoming_id
        rows.append(_render_queue_row(item, is_current=is_current, show_move_next=can_move_next))
        projected_count = projections.get(item.id, 0)
        if projected_count > 0:
            rows.append(_render_projected_ad_row(projected_count))

    return h.section(class_="card", id="queue-panel")[
        h.div(class_="card-header-row")[
            h.div[
                h.h3(class_="card-title")[heading],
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
        _render_played_fold(window.played, show_played) if window.played else None,
        (
            h.div(class_="empty-state")[
                "La cola está vacía. Añade vídeos desde el acceso rápido o activa una playlist."
            ]
            if not rows
            else h.div(class_="quick-list")[*rows]
        ),
        (
            _render_queue_expand_bar(window_limit, window.remaining_count)
            if window.remaining_count > 0 and window_limit > 0
            else None
        ),
    ]


def _render_quick_cast_row(item: MediaFile) -> h.Element:
    is_ad = item.media_type == "ad"
    type_badge = "Anuncio" if is_ad else "Vídeo"
    dur = _fmt_time(item.duration_sec) if item.duration_sec is not None else "—"
    actions: list[h.Node] = []
    if is_ad:
        actions.append(
            h.button(
                type="button",
                class_="btn btn-amber",
                **{"data-on:click": f"@post('/player/inject-ad?ad_id={item.id}')"},
            )["★ Inyectar"]
        )
    actions.extend(
        [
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
        ]
    )
    return h.div(class_="quick-row", data_media_id=str(item.id))[
        _render_thumb(item, "media-thumb"),
        h.div(class_="media-main")[
            h.span(class_="media-title")[item.title],
            h.div(class_="media-meta")[
                h.span(class_="badge badge-cast")[type_badge],
                h.span[dur],
            ],
        ],
        h.div(class_="header-actions")[actions],
    ]


def render_panel_catalog(
    page_data: MediaPage,
    *,
    active_letter: str = "",
) -> h.Element:
    """Contenedor `#panel-quick-cast-list` parcheable vía SSE (sin inputs dentro)."""
    return h.div(id="panel-quick-cast-list", class_="catalog-panel")[
        render_az_bar(
            active_letter=active_letter,
            available_letters=page_data.available_letters,
            letter_signal="panelLetter",
            page_signal="panelPage",
            endpoint="/panel/catalog",
        ),
        (
            h.div(class_="empty-state")["No hay archivos en cast/ que coincidan con el filtro."]
            if not page_data.items
            else h.div(class_="quick-list")[
                *[_render_quick_cast_row(item) for item in page_data.items]
            ]
        ),
        render_pagination_bar(
            page=page_data.page,
            total_pages=page_data.total_pages,
            total=page_data.total,
            page_size=page_data.page_size,
            page_signal="panelPage",
            endpoint="/panel/catalog",
        ),
    ]


def _filter_chip(label: str, value: str) -> h.Element:
    return h.button(
        type="button",
        class_="chip",
        **{
            "data-class:is-active": f"$panelFilter == '{value}'",
            "data-on:click": (
                f"$panelFilter = '{value}'; $panelLetter = ''; $panelPage = 1; "
                "@get('/panel/catalog')"
            ),
        },
    )[label]


def _render_panel_catalog_toolbar() -> h.Element:
    return h.div(class_="catalog-toolbar")[
        h.div(class_="catalog-search-row")[
            h.input(
                id="panel-cast-search",
                type="search",
                placeholder="Buscar en cast/...",
                class_="search-input",
                data_osk="text",
                data_bind="panelSearch",
                **{"data-on:input__debounce.200ms": "$panelPage = 1; @get('/panel/catalog')"},
            ),
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Limpiar búsqueda",
                **{"data-on:click": ("$panelSearch = ''; $panelPage = 1; @get('/panel/catalog')")},
            )["✕"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Abrir teclado en pantalla",
                data_osk_trigger="panel-cast-search",
            )["⌨"],
        ],
        h.div(class_="catalog-controls-row")[
            h.div(class_="chips-row", role="group", aria_label="Filtrar catálogo")[
                _filter_chip("Vídeos", "videos"),
                _filter_chip("Anuncios", "ads"),
                _filter_chip("Todos", "all"),
            ],
            h.select(
                class_="select-input",
                aria_label="Ordenar catálogo",
                data_bind="panelSort",
                **{"data-on:change": "$panelPage = 1; @get('/panel/catalog')"},
            )[
                *[
                    h.option(value=val, selected=(val == "title_asc"))[label]
                    for val, label in SORT_OPTIONS
                ]
            ],
        ],
    ]


def _render_ad_picker_row(ad: MediaFile) -> h.Element:
    prio_label, prio_cls = _PRIORITY_LABELS.get(ad.ad_priority, ("Media", "badge-remux"))
    status_label = "Activo" if ad.active else "Inactivo"
    status_cls = "badge badge-ready" if ad.active else "badge badge-stage"
    dur = _fmt_time(ad.duration_sec) if ad.duration_sec is not None else "—"
    return h.div(class_="quick-row", data_ad_id=str(ad.id))[
        _render_thumb(ad, "media-thumb"),
        h.div(class_="media-main")[
            h.span(class_="media-title")[ad.title],
            h.div(class_="media-meta")[
                h.span[dur],
                h.span(class_=f"badge {prio_cls}")[prio_label],
                h.span(class_=status_cls)[status_label],
            ],
        ],
        h.button(
            type="button",
            class_="btn btn-amber",
            **{
                "data-on:click": (
                    f"$adPickerOpen = false; @post('/player/inject-ad?ad_id={ad.id}')"
                )
            },
        )["★ Inyectar"],
    ]


def render_ad_picker_list(ads: list[MediaFile]) -> h.Element:
    """Contenedor `#ad-picker-list` parcheable vía SSE."""
    return h.div(id="ad-picker-list", class_="ad-modal-list")[
        (
            h.div(class_="empty-state")["No hay anuncios que coincidan con la búsqueda."]
            if not ads
            else h.div(class_="quick-list")[*[_render_ad_picker_row(ad) for ad in ads]]
        )
    ]


def _render_ad_picker_modal(ads: list[MediaFile]) -> h.Element:
    return h.div(
        id="ad-picker-modal",
        class_="qr-modal-backdrop",
        style="display: none;",
        **{"data-show": "$adPickerOpen"},
    )[
        h.div(class_="qr-modal ad-modal")[
            h.div(class_="card-header-row")[
                h.h3(class_="card-title")[f"Elegir anuncio ({len(ads)})"],
                h.button(
                    type="button",
                    class_="icon-btn",
                    aria_label="Cerrar selector de anuncios",
                    **{"data-on:click": "$adPickerOpen = false"},
                )["✕"],
            ],
            h.div(class_="ad-modal-toolbar")[
                h.div(class_="catalog-search-row")[
                    h.input(
                        id="ad-picker-search",
                        type="search",
                        placeholder="Buscar anuncio...",
                        class_="search-input",
                        data_osk="text",
                        data_bind="adPickerSearch",
                        **{"data-on:input__debounce.200ms": "@get('/panel/ads-picker')"},
                    ),
                    h.button(
                        type="button",
                        class_="icon-btn",
                        aria_label="Limpiar búsqueda de anuncios",
                        **{"data-on:click": ("$adPickerSearch = ''; @get('/panel/ads-picker')")},
                    )["✕"],
                ],
                h.label(class_="checkbox-row")[
                    h.input(
                        type="checkbox",
                        data_bind="adPickerOnlyActive",
                        **{"data-on:change": "@get('/panel/ads-picker')"},
                    ),
                    "Solo activos",
                ],
            ],
            render_ad_picker_list(ads),
        ]
    ]


def _render_qr_modal(mobile_url: str) -> h.Element:
    return h.div(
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
    ]


def render_player_bar_page(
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
    mobile_url: str,
    is_mock: bool,
) -> tuple[str, h.Node]:
    """Devuelve `(body_signals_json, content)` para el Panel principal `/`."""
    signals = build_player_signals(status, conn)
    signals.update(
        {
            "qrOpen": False,
            "panelSearch": "",
            "panelFilter": "videos",
            "panelLetter": "",
            "panelSort": "title_asc",
            "panelPage": 1,
            "adPickerOpen": False,
            "adPickerSearch": "",
            "adPickerOnlyActive": False,
        }
    )
    signals_json = json.dumps(signals)
    ad_status = describe_ad_status(settings, state, active_ads_count)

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
        render_now_playing_card(
            status,
            conn,
            current_media,
            ad_status_text=ad_status,
            active_ads_count=active_ads_count,
        ),
        h.div(class_="panel-grid")[
            render_queue_panel(queue, state, settings, active_ads_count),
            h.section(class_="card")[
                h.div(class_="card-header-row")[
                    h.h3(class_="card-title")["Acceso rápido a emisión (cast/)"],
                    h.button(
                        type="button",
                        class_="btn btn-amber",
                        **{"data-on:click": "$adPickerOpen = true"},
                    )[f"★ Elegir anuncio ({len(cast_ads)})"],
                ],
                _render_panel_catalog_toolbar(),
                render_panel_catalog(catalog_page),
            ],
        ],
        _render_qr_modal(mobile_url),
        _render_ad_picker_modal(cast_ads),
    ]
    return signals_json, content
