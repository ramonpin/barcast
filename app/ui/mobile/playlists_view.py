"""Vistas móviles de Listas de Reproducción (`/m/playlists`, `/new`, `/{id}`)."""

from __future__ import annotations

import json

import htpy as h

from app.database import MediaFile, MediaPage, Playlist, PlaylistItem
from app.ui.catalog import (
    SORT_OPTIONS,
    PlaylistItemsPage,
    render_az_bar,
    render_pagination_bar,
)


def _fmt_dur(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins:02d}m" if hours > 0 else f"{mins:02d}:{secs:02d}"


def render_mobile_playlists_page(
    *,
    playlists: list[Playlist],
    stats: dict[int, tuple[int, float]],
    active_playlist_id: int | None,
) -> h.Node:
    active_pl = next((p for p in playlists if p.id == active_playlist_id), None)
    return [
        h.div[
            h.h1(class_="m-page-title")["Listas de Reproducción"],
            h.p(class_="m-page-sub")["Cambia, crea y edita playlists del bar."],
        ],
        h.a(href="/m/playlists/new", class_="m-btn m-btn-green m-btn-block")[
            "+ Crear nueva playlist"
        ],
        (
            h.section(class_="m-card m-card-active")[
                h.span(class_="m-badge m-badge-ok")["ACTIVA EN SALA"],
                h.div(class_="m-now-title")[active_pl.name],
                h.div(class_="m-row-meta")[
                    f"{stats.get(active_pl.id, (0, 0.0))[0]} vídeo(s) · "
                    f"{_fmt_dur(stats.get(active_pl.id, (0, 0.0))[1])}"
                ],
                h.div(class_="m-actions")[
                    h.a(href=f"/m/playlists/{active_pl.id}", class_="m-btn m-btn-sm")["Editar"],
                    h.button(
                        type="button",
                        class_="m-btn m-btn-sm",
                        **{"data-on:click": "@post('/m/queue/shuffle')"},
                    )["Mezclar cola"],
                ],
            ]
            if active_pl is not None
            else None
        ),
        h.section(class_="m-card")[
            h.span(class_="m-card-title")[f"Tus playlists ({len(playlists)})"],
            (
                h.div(class_="m-empty")["Aún no hay playlists creadas."]
                if not playlists
                else h.div(class_="m-list")[
                    *[
                        h.div(class_="m-row")[
                            h.div(class_="m-row-main")[
                                h.span(class_="m-row-title")[pl.name],
                                h.div(class_="m-row-meta")[
                                    f"{stats.get(pl.id, (0, 0.0))[0]} vídeo(s) · "
                                    f"{_fmt_dur(stats.get(pl.id, (0, 0.0))[1])}",
                                    h.span(class_="m-badge m-badge-cyan")["Aleatorio"]
                                    if pl.shuffle
                                    else None,
                                    h.span(class_="m-badge m-badge-amber")["Bucle"]
                                    if pl.loop
                                    else None,
                                ],
                            ],
                            h.div(class_="m-actions")[
                                h.button(
                                    type="button",
                                    class_="m-btn m-btn-sm m-btn-cyan",
                                    **{"data-on:click": f"@post('/m/playlists/{pl.id}/activate')"},
                                )["▶"],
                                h.a(href=f"/m/playlists/{pl.id}", class_="m-btn m-btn-sm")["✎"],
                            ],
                        ]
                        for pl in playlists
                    ]
                ]
            ),
        ],
    ]


def render_mobile_new_playlist_page() -> h.Node:
    return [
        h.h1(class_="m-page-title")["Nueva Playlist"],
        h.section(class_="m-card")[
            h.form(method="post", action="/m/playlists", class_="m-form")[
                h.div(class_="m-field")[
                    h.label(for_="name", class_="m-label")["Nombre de la lista"],
                    h.input(
                        id="name",
                        name="name",
                        type="text",
                        class_="m-input",
                        placeholder="Ej. Rock Clásico",
                        required=True,
                    ),
                ],
                h.label(class_="m-check")[
                    h.input(type="checkbox", name="shuffle", value="1"),
                    "Orden aleatorio (shuffle)",
                ],
                h.label(class_="m-check")[
                    h.input(type="checkbox", name="loop", value="1"),
                    "Repetir en bucle (loop)",
                ],
                h.button(type="submit", class_="m-btn m-btn-green m-btn-block")["Crear playlist"],
                h.a(href="/m/playlists", class_="m-btn m-btn-block")["Cancelar"],
            ]
        ],
    ]


def _render_mobile_item_row(playlist_id: int, item: PlaylistItem) -> h.Element:
    base = f"/m/playlists/{playlist_id}/items/{item.id}"
    return h.div(class_="m-row", data_playlist_item_id=str(item.id))[
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[f"{item.position + 1}. {item.media.title}"],
            h.span(class_="m-row-meta")[_fmt_dur(item.media.duration_sec or 0.0)],
        ],
        h.div(class_="m-actions")[
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                aria_label="Mover al principio",
                disabled=item.position == 0,
                **{"data-on:click": f"@post('{base}/move-top')"},
            )["⤒"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                aria_label="Subir",
                **{"data-on:click": f"@post('{base}/move?direction=-1')"},
            )["↑"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                aria_label="Bajar",
                **{"data-on:click": f"@post('{base}/move?direction=1')"},
            )["↓"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                aria_label="Quitar",
                **{"data-on:click": f"@post('{base}/remove')"},
            )["✕"],
        ],
    ]


def render_mobile_playlist_items_panel(
    playlist_id: int,
    items_page: PlaylistItemsPage,
) -> h.Element:
    """Contenedor `#mobile-playlist-items-panel` parcheable vía SSE."""
    return h.div(id="mobile-playlist-items-panel")[
        h.div(class_="m-card-header")[
            h.span(class_="m-card-title")[
                f"En lista ({items_page.total_all} · {_fmt_dur(items_page.total_duration_sec)})"
            ],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                disabled=items_page.total_all == 0,
                **{"data-on:click": f"@post('/m/playlists/{playlist_id}/items/clear')"},
            )["Vaciar lista"],
        ],
        (
            h.div(class_="m-empty")["Esta playlist está vacía."]
            if not items_page.items
            else h.div(class_="m-list")[
                *[_render_mobile_item_row(playlist_id, it) for it in items_page.items]
            ]
        ),
        render_pagination_bar(
            page=items_page.page,
            total_pages=items_page.total_pages,
            total=items_page.total_filtered,
            page_size=items_page.page_size,
            page_signal="mPlItemsPage",
            endpoint=f"/m/playlists/{playlist_id}/items-list",
            mobile=True,
        ),
    ]


def _render_mobile_catalog_row(
    playlist_id: int,
    video: MediaFile,
    *,
    in_playlist: bool,
) -> h.Element:
    return h.div(class_="m-row", data_catalog_media_id=str(video.id))[
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[video.title],
            h.div(class_="m-row-meta")[
                h.span[_fmt_dur(video.duration_sec or 0.0)],
                h.span(class_="m-badge m-badge-ok")["En lista"] if in_playlist else None,
            ],
        ],
        h.button(
            type="button",
            class_="m-btn m-btn-sm m-btn-cyan",
            **{"data-on:click": f"@post('/m/playlists/{playlist_id}/items/add/{video.id}')"},
        )["+ Añadir"],
    ]


def render_mobile_playlist_catalog_panel(
    playlist_id: int,
    page_data: MediaPage,
    playlist_media_ids: set[int],
    *,
    active_letter: str = "",
    total_cast_videos: int = 0,
) -> h.Element:
    """Contenedor `#mobile-playlist-catalog-panel` parcheable vía SSE."""
    endpoint = f"/m/playlists/{playlist_id}/catalog"
    return h.div(id="mobile-playlist-catalog-panel")[
        h.div(class_="m-bulk-actions")[
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                disabled=page_data.total == 0,
                **{"data-on:click": f"@post('/m/playlists/{playlist_id}/items/bulk-add')"},
            )[f"+ Añadir filtrados ({page_data.total})"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                disabled=total_cast_videos == 0,
                **{
                    "data-on:click": f"@post('/m/playlists/{playlist_id}/items/bulk-add?scope=all')"
                },
            )[f"+ Añadir todos ({total_cast_videos})"],
        ],
        render_az_bar(
            active_letter=active_letter,
            available_letters=page_data.available_letters,
            letter_signal="mPlLetter",
            page_signal="mPlPage",
            endpoint=endpoint,
            mobile=True,
        ),
        (
            h.div(class_="m-empty")["No hay vídeos que coincidan."]
            if not page_data.items
            else h.div(class_="m-list")[
                *[
                    _render_mobile_catalog_row(
                        playlist_id,
                        v,
                        in_playlist=v.id in playlist_media_ids,
                    )
                    for v in page_data.items
                ]
            ]
        ),
        render_pagination_bar(
            page=page_data.page,
            total_pages=page_data.total_pages,
            total=page_data.total,
            page_size=page_data.page_size,
            page_signal="mPlPage",
            endpoint=endpoint,
            mobile=True,
        ),
    ]


def _render_mobile_playlist_options(playlist: Playlist) -> h.Element:
    return h.section(
        class_="m-card",
        style="display: none;",
        **{"data-show": "$mPlTab == 'options'"},
    )[
        h.span(class_="m-card-title")["Opciones"],
        h.form(method="post", action=f"/m/playlists/{playlist.id}", class_="m-form")[
            h.input(
                name="name",
                type="text",
                class_="m-input",
                value=playlist.name,
                required=True,
            ),
            h.label(class_="m-check")[
                h.input(type="checkbox", name="shuffle", value="1", checked=playlist.shuffle),
                "Aleatorio (shuffle)",
            ],
            h.label(class_="m-check")[
                h.input(type="checkbox", name="loop", value="1", checked=playlist.loop),
                "Bucle (loop)",
            ],
            h.button(type="submit", class_="m-btn m-btn-green m-btn-block")["Guardar cambios"],
        ],
        h.form(method="post", action=f"/m/playlists/{playlist.id}/delete")[
            h.button(type="submit", class_="m-btn m-btn-danger m-btn-block")["Eliminar playlist"]
        ],
    ]


def render_mobile_playlist_editor_page(
    *,
    playlist: Playlist,
    items_page: PlaylistItemsPage,
    catalog_page: MediaPage,
    playlist_media_ids: set[int],
    total_cast_videos: int,
    saved: bool = False,
) -> tuple[str, h.Node]:
    """Devuelve `(signals_json, content)` para `/m/playlists/{id}` en 3 pestañas."""
    signals_json = json.dumps(
        {
            "mPlTab": "items",
            "mPlSearch": "",
            "mPlLetter": "",
            "mPlSort": "title_asc",
            "mPlPage": 1,
            "mPlHideAdded": False,
            "mPlItemsSearch": "",
            "mPlItemsPage": 1,
        }
    )
    items_endpoint = f"/m/playlists/{playlist.id}/items-list"
    cat_endpoint = f"/m/playlists/{playlist.id}/catalog"
    content: list[h.Node] = [
        h.div[
            h.h1(class_="m-page-title")[playlist.name],
            h.p(class_="m-page-sub")["Edita orden, opciones y vídeos sin recargar."],
        ],
        h.div(class_="m-info")["Cambios guardados."] if saved else None,
        h.button(
            type="button",
            class_="m-btn m-btn-cyan m-btn-block",
            **{"data-on:click": f"@post('/m/playlists/{playlist.id}/activate')"},
        )["▶ Reproducir en Sala"],
        h.div(class_="m-segmented m-segmented-3", role="tablist")[
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mPlTab == 'items'",
                    "data-on:click": "$mPlTab = 'items'",
                },
            )["En lista"],
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mPlTab == 'add'",
                    "data-on:click": "$mPlTab = 'add'",
                },
            )["Añadir vídeos"],
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mPlTab == 'options'",
                    "data-on:click": "$mPlTab = 'options'",
                },
            )["Opciones"],
        ],
        h.section(class_="m-card", **{"data-show": "$mPlTab == 'items'"})[
            h.div(class_="m-catalog-toolbar")[
                h.input(
                    id="mobile-pl-items-search",
                    type="search",
                    placeholder="Filtrar en esta lista...",
                    class_="m-input",
                    data_bind="mPlItemsSearch",
                    **{
                        "data-on:input__debounce.200ms": (
                            f"$mPlItemsPage = 1; @get('{items_endpoint}')"
                        )
                    },
                ),
            ],
            render_mobile_playlist_items_panel(playlist.id, items_page),
        ],
        h.section(
            class_="m-card",
            style="display: none;",
            **{"data-show": "$mPlTab == 'add'"},
        )[
            h.div(class_="m-catalog-toolbar")[
                h.input(
                    id="mobile-pl-catalog-search",
                    type="search",
                    placeholder="Buscar vídeo en cast/...",
                    class_="m-input",
                    data_bind="mPlSearch",
                    **{"data-on:input__debounce.200ms": (f"$mPlPage = 1; @get('{cat_endpoint}')")},
                ),
                h.select(
                    class_="m-select",
                    aria_label="Ordenar catálogo",
                    data_bind="mPlSort",
                    **{"data-on:change": f"$mPlPage = 1; @get('{cat_endpoint}')"},
                )[
                    *[
                        h.option(value=val, selected=(val == "title_asc"))[label]
                        for val, label in SORT_OPTIONS
                    ]
                ],
                h.label(class_="m-check")[
                    h.input(
                        type="checkbox",
                        data_bind="mPlHideAdded",
                        **{"data-on:change": f"$mPlPage = 1; @get('{cat_endpoint}')"},
                    ),
                    "Ocultar ya en lista",
                ],
            ],
            render_mobile_playlist_catalog_panel(
                playlist.id,
                catalog_page,
                playlist_media_ids,
                total_cast_videos=total_cast_videos,
            ),
        ],
        _render_mobile_playlist_options(playlist),
    ]
    return signals_json, content
