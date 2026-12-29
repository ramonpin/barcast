"""Vistas de gestión y edición sin recargas de Playlists (`/playlists`, `/playlists/{id}`)."""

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


def _fmt_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    return f"{mins:02d}:{secs:02d}"


def _render_thumb(media: MediaFile, css_class: str) -> h.Node:
    if media.thumbnail_path:
        return h.img(src=f"/thumbs/{media.id}", alt="", class_=css_class, loading="lazy")
    return h.div(class_=f"{css_class} thumb-placeholder")["▶"]


def _render_playlist_card(
    playlist: Playlist,
    stats: tuple[int, float],
    *,
    is_active: bool,
) -> h.Element:
    count, total_dur = stats
    badges: list[h.Node] = []
    if is_active:
        badges.append(h.span(class_="badge badge-ready")["ACTIVA"])
    if playlist.shuffle:
        badges.append(h.span(class_="badge badge-cast")["Aleatorio"])
    if playlist.loop:
        badges.append(h.span(class_="badge badge-remux")["Bucle"])

    return h.div(class_="kv-row playlist-row")[
        h.div[
            h.div(class_="media-title")[playlist.name],
            h.div(class_="media-meta")[
                h.span[f"{count} vídeo(s) · {_fmt_duration(total_dur)}"],
                *badges,
            ],
        ],
        h.div(class_="header-actions")[
            h.button(
                type="button",
                class_="btn btn-success",
                **{"data-on:click": f"@post('/playlists/{playlist.id}/activate')"},
            )["Reproducir en Sala"],
            h.a(href=f"/playlists/{playlist.id}", class_="btn")["Editar"],
            h.form(method="post", action=f"/playlists/{playlist.id}/delete", class_="mode-form")[
                h.button(type="submit", class_="btn")["Eliminar"]
            ],
        ],
    ]


def render_playlists_page(
    *,
    playlists: list[Playlist],
    stats: dict[int, tuple[int, float]],
    active_playlist_id: int | None,
) -> h.Node:
    """Renderiza el listado CRUD de playlists y creación rápida."""
    return [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Playlists"],
                h.p(class_="page-subtitle")[
                    "Al activar una playlist se copia a la cola activa sin modificarla."
                ],
            ],
            h.a(href="/", class_="btn")["Ver Cola Activa"],
        ],
        h.section(class_="card")[
            h.h3(class_="card-title")["Crear nueva playlist"],
            h.form(method="post", action="/playlists", class_="inline-form")[
                h.input(
                    id="new-playlist-name",
                    name="name",
                    type="text",
                    class_="text-input",
                    placeholder="Nombre de la playlist (ej. Rock Viernes)",
                    aria_label="Nombre de la playlist",
                    required=True,
                    data_osk="text",
                ),
                h.button(
                    type="button",
                    class_="icon-btn",
                    data_osk_trigger="new-playlist-name",
                    aria_label="Abrir teclado en pantalla",
                )["⌨"],
                h.label(class_="checkbox-row")[
                    h.input(type="checkbox", name="shuffle", value="1"),
                    "Aleatorio",
                ],
                h.label(class_="checkbox-row")[
                    h.input(type="checkbox", name="loop", value="1"),
                    "Bucle",
                ],
                h.button(type="submit", class_="btn btn-primary")["Crear playlist"],
            ],
        ],
        h.section(class_="card")[
            h.h3(class_="card-title")[f"Tus playlists ({len(playlists)})"],
            (
                h.div(class_="empty-state")[
                    "Aún no has creado playlists. Usa el formulario superior para añadir una."
                ]
                if not playlists
                else h.div(class_="kv-list")[
                    *[
                        _render_playlist_card(
                            pl,
                            stats.get(pl.id, (0, 0.0)),
                            is_active=pl.id == active_playlist_id,
                        )
                        for pl in playlists
                    ]
                ]
            ),
        ],
    ]


def _render_config_fold(playlist: Playlist) -> h.Element:
    badges: list[h.Node] = []
    if playlist.shuffle:
        badges.append(h.span(class_="badge badge-cast")["Aleatorio"])
    if playlist.loop:
        badges.append(h.span(class_="badge badge-remux")["Bucle"])
    return h.details(class_="advanced-fold")[
        h.summary(class_="advanced-fold-summary")[
            h.span["Configuración de la playlist"],
            h.span(class_="header-actions")[badges] if badges else None,
        ],
        h.form(method="post", action=f"/playlists/{playlist.id}", class_="form-grid")[
            h.div(class_="form-field")[
                h.label(for_="playlist_name", class_="form-label")["Nombre"],
                h.input(
                    id="playlist_name",
                    name="name",
                    type="text",
                    class_="text-input",
                    value=playlist.name,
                    required=True,
                    data_osk="text",
                ),
            ],
            h.label(class_="checkbox-row")[
                h.input(
                    type="checkbox",
                    name="shuffle",
                    value="1",
                    checked=playlist.shuffle,
                ),
                "Reproducir en orden aleatorio (shuffle)",
            ],
            h.label(class_="checkbox-row")[
                h.input(
                    type="checkbox",
                    name="loop",
                    value="1",
                    checked=playlist.loop,
                ),
                "Repetir al finalizar (bucle)",
            ],
            h.div[h.button(type="submit", class_="btn btn-primary")["Guardar cambios"]],
        ],
    ]


def _render_catalog_toolbar(playlist_id: int) -> h.Element:
    endpoint = f"/playlists/{playlist_id}/catalog"
    return h.div(class_="catalog-toolbar")[
        h.div(class_="catalog-search-row")[
            h.input(
                id="pl-catalog-search",
                type="search",
                placeholder="Buscar vídeo en videos/cast/...",
                class_="search-input",
                data_osk="text",
                data_bind="plSearch",
                **{"data-on:input__debounce.200ms": f"$plPage = 1; @get('{endpoint}')"},
            ),
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Limpiar búsqueda de catálogo",
                **{"data-on:click": f"$plSearch = ''; $plPage = 1; @get('{endpoint}')"},
            )["✕"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Abrir teclado en pantalla",
                data_osk_trigger="pl-catalog-search",
            )["⌨"],
        ],
        h.div(class_="catalog-controls-row")[
            h.label(class_="checkbox-row")[
                h.input(
                    type="checkbox",
                    data_bind="plHideAdded",
                    **{"data-on:change": f"$plPage = 1; @get('{endpoint}')"},
                ),
                "Ocultar ya en lista",
            ],
            h.select(
                class_="select-input",
                aria_label="Ordenar catálogo de playlist",
                data_bind="plSort",
                **{"data-on:change": f"$plPage = 1; @get('{endpoint}')"},
            )[
                *[
                    h.option(value=val, selected=(val == "title_asc"))[label]
                    for val, label in SORT_OPTIONS
                ]
            ],
        ],
    ]


def _render_catalog_row(playlist_id: int, video: MediaFile, *, in_playlist: bool) -> h.Element:
    dur = _fmt_duration(video.duration_sec or 0.0)
    return h.div(class_="quick-row", data_catalog_media_id=str(video.id))[
        _render_thumb(video, "media-thumb"),
        h.div(class_="media-main")[
            h.span(class_="media-title")[video.title],
            h.div(class_="media-meta")[
                h.span[dur],
                h.span(class_="badge badge-ready")["En lista"] if in_playlist else None,
            ],
        ],
        h.button(
            type="button",
            class_="btn btn-success",
            **{"data-on:click": f"@post('/playlists/{playlist_id}/items/add/{video.id}')"},
        )["+ Añadir"],
    ]


def render_playlist_catalog_panel(
    playlist_id: int,
    page_data: MediaPage,
    playlist_media_ids: set[int],
    *,
    active_letter: str = "",
    total_cast_videos: int = 0,
) -> h.Element:
    """Contenedor `#playlist-catalog-panel` parcheable vía SSE (sin inputs dentro)."""
    endpoint = f"/playlists/{playlist_id}/catalog"
    return h.div(id="playlist-catalog-panel", class_="catalog-panel")[
        h.div(class_="bulk-actions-bar")[
            h.button(
                type="button",
                class_="btn",
                disabled=page_data.total == 0,
                **{"data-on:click": f"@post('/playlists/{playlist_id}/items/bulk-add')"},
            )[f"+ Añadir filtrados ({page_data.total})"],
            h.button(
                type="button",
                class_="btn",
                disabled=total_cast_videos == 0,
                **{"data-on:click": f"@post('/playlists/{playlist_id}/items/bulk-add?scope=all')"},
            )[f"+ Añadir todos ({total_cast_videos})"],
        ],
        render_az_bar(
            active_letter=active_letter,
            available_letters=page_data.available_letters,
            letter_signal="plLetter",
            page_signal="plPage",
            endpoint=endpoint,
        ),
        (
            h.div(class_="empty-state")["No hay vídeos en cast/ que coincidan con el filtro."]
            if not page_data.items
            else h.div(class_="quick-list")[
                *[
                    _render_catalog_row(
                        playlist_id,
                        video,
                        in_playlist=video.id in playlist_media_ids,
                    )
                    for video in page_data.items
                ]
            ]
        ),
        render_pagination_bar(
            page=page_data.page,
            total_pages=page_data.total_pages,
            total=page_data.total,
            page_size=page_data.page_size,
            page_signal="plPage",
            endpoint=endpoint,
        ),
    ]


def _render_playlist_item_row(playlist_id: int, item: PlaylistItem) -> h.Element:
    base = f"/playlists/{playlist_id}/items/{item.id}"
    return h.div(class_="kv-row", data_playlist_item_id=str(item.id))[
        h.div(class_="queue-row-main")[
            h.div(class_="kv-key")[f"{item.position + 1}. {item.media.title}"],
            h.div(class_="media-meta")[_fmt_duration(item.media.duration_sec or 0.0)],
        ],
        h.div(class_="header-actions")[
            h.button(
                type="button",
                class_="icon-btn",
                title="Mover al principio",
                aria_label="Mover al principio",
                disabled=item.position == 0,
                **{"data-on:click": f"@post('{base}/move-top')"},
            )["⤒"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Subir en playlist",
                **{"data-on:click": f"@post('{base}/move?direction=-1')"},
            )["↑"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Bajar en playlist",
                **{"data-on:click": f"@post('{base}/move?direction=1')"},
            )["↓"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Quitar de la playlist",
                **{"data-on:click": f"@post('{base}/remove')"},
            )["✕"],
        ],
    ]


def render_playlist_items_panel(
    playlist_id: int,
    items_page: PlaylistItemsPage,
) -> h.Element:
    """Contenedor `#playlist-items-panel` parcheable vía SSE (sin inputs dentro)."""
    heading = (
        f"Vídeos en esta playlist ({items_page.total_all} · "
        f"{_fmt_duration(items_page.total_duration_sec)})"
    )
    return h.div(id="playlist-items-panel", class_="catalog-panel")[
        h.div(class_="card-header-row")[
            h.h3(class_="card-title")[heading],
            h.button(
                type="button",
                class_="btn",
                disabled=items_page.total_all == 0,
                **{"data-on:click": f"@post('/playlists/{playlist_id}/items/clear')"},
            )["Vaciar lista"],
        ],
        (
            h.div(class_="empty-state")["Esta playlist todavía está vacía."]
            if not items_page.items
            else h.div(class_="quick-list")[
                *[_render_playlist_item_row(playlist_id, it) for it in items_page.items]
            ]
        ),
        render_pagination_bar(
            page=items_page.page,
            total_pages=items_page.total_pages,
            total=items_page.total_filtered,
            page_size=items_page.page_size,
            page_signal="plItemsPage",
            endpoint=f"/playlists/{playlist_id}/items-list",
        ),
    ]


def render_playlist_editor_page(
    *,
    playlist: Playlist,
    items_page: PlaylistItemsPage,
    catalog_page: MediaPage,
    playlist_media_ids: set[int],
    total_cast_videos: int,
    saved: bool = False,
) -> tuple[str, h.Node]:
    """Devuelve `(signals_json, content)` para `/playlists/{id}` sin `<select>` masivo."""
    signals_json = json.dumps(
        {
            "plSearch": "",
            "plLetter": "",
            "plSort": "title_asc",
            "plPage": 1,
            "plHideAdded": False,
            "plItemsSearch": "",
            "plItemsPage": 1,
        }
    )
    items_endpoint = f"/playlists/{playlist.id}/items-list"
    content: list[h.Node] = [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")[f"Editar: {playlist.name}"],
                h.p(class_="page-subtitle")[
                    "Añade, busca y ordena vídeos de videos/cast/ sin recargar la página."
                ],
            ],
            h.div(class_="header-actions")[
                h.button(
                    type="button",
                    class_="btn btn-success",
                    **{"data-on:click": f"@post('/playlists/{playlist.id}/activate')"},
                )["Reproducir en Sala"],
                h.a(href="/playlists", class_="btn")["Volver a Playlists"],
            ],
        ],
        (
            h.div(class_="info-banner", style="border-color: var(--accent-emerald);")[
                "Cambios guardados en la playlist."
            ]
            if saved
            else None
        ),
        h.div(class_="panel-grid")[
            h.div(class_="catalog-panel")[
                _render_config_fold(playlist),
                h.section(class_="card")[
                    h.h3(class_="card-title")["Catálogo de vídeos (videos/cast/)"],
                    _render_catalog_toolbar(playlist.id),
                    render_playlist_catalog_panel(
                        playlist.id,
                        catalog_page,
                        playlist_media_ids,
                        total_cast_videos=total_cast_videos,
                    ),
                ],
            ],
            h.section(class_="card")[
                h.div(class_="catalog-search-row")[
                    h.input(
                        id="pl-items-search",
                        type="search",
                        placeholder="Filtrar en esta playlist...",
                        class_="search-input",
                        data_osk="text",
                        data_bind="plItemsSearch",
                        **{
                            "data-on:input__debounce.200ms": (
                                f"$plItemsPage = 1; @get('{items_endpoint}')"
                            )
                        },
                    ),
                    h.button(
                        type="button",
                        class_="icon-btn",
                        aria_label="Limpiar filtro de playlist",
                        **{
                            "data-on:click": (
                                f"$plItemsSearch = ''; $plItemsPage = 1; @get('{items_endpoint}')"
                            )
                        },
                    )["✕"],
                    h.button(
                        type="button",
                        class_="icon-btn",
                        aria_label="Abrir teclado en pantalla",
                        data_osk_trigger="pl-items-search",
                    )["⌨"],
                ],
                render_playlist_items_panel(playlist.id, items_page),
            ],
        ],
    ]
    return signals_json, content
