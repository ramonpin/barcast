"""Vistas de gestión y edición de Playlists (`/playlists`, `/playlists/{id}`)."""

from __future__ import annotations

import htpy as h

from app.database import MediaFile, Playlist, PlaylistItem


def _fmt_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m"
    return f"{mins:02d}:{secs:02d}"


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


def render_playlist_editor_page(
    *,
    playlist: Playlist,
    items: list[PlaylistItem],
    cast_videos: list[MediaFile],
    saved: bool = False,
) -> h.Node:
    """Editor de nombre, opciones (`shuffle`, `loop`) y vídeos `cast/` de una playlist."""
    return [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")[f"Editar: {playlist.name}"],
                h.p(class_="page-subtitle")[
                    "Ordena los vídeos listos en media/videos/cast/ para esta lista."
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
            h.section(class_="card")[
                h.h3(class_="card-title")["Configuración de la playlist"],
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
                    h.div[h.button(type="submit", class_="btn btn-primary")["Guardar cambios"],],
                ],
                h.h3(class_="card-title")["Añadir vídeo (videos/cast/)"],
                (
                    h.div(class_="empty-state")["No hay vídeos en media/videos/cast/."]
                    if not cast_videos
                    else h.form(
                        method="post",
                        action=f"/playlists/{playlist.id}/items",
                        class_="inline-form",
                    )[
                        h.select(name="media_id", class_="select-input", required=True)[
                            *[h.option(value=str(v.id))[v.title] for v in cast_videos]
                        ],
                        h.button(type="submit", class_="btn btn-success")["+ Añadir"],
                    ]
                ),
            ],
            h.section(class_="card")[
                h.h3(class_="card-title")[f"Vídeos en esta playlist ({len(items)})"],
                (
                    h.div(class_="empty-state")["Esta playlist todavía está vacía."]
                    if not items
                    else h.div(class_="kv-list")[
                        *[
                            h.div(class_="kv-row")[
                                h.div[
                                    h.div(class_="kv-key")[f"{idx + 1}. {it.media.title}"],
                                    h.div(class_="media-meta")[
                                        _fmt_duration(it.media.duration_sec or 0.0)
                                    ],
                                ],
                                h.div(class_="header-actions")[
                                    h.form(
                                        method="post",
                                        action=(
                                            f"/playlists/{playlist.id}/items/{it.id}/move"
                                            "?direction=-1"
                                        ),
                                        class_="mode-form",
                                    )[h.button(type="submit", class_="icon-btn")["↑"]],
                                    h.form(
                                        method="post",
                                        action=(
                                            f"/playlists/{playlist.id}/items/{it.id}/move"
                                            "?direction=1"
                                        ),
                                        class_="mode-form",
                                    )[h.button(type="submit", class_="icon-btn")["↓"]],
                                    h.form(
                                        method="post",
                                        action=f"/playlists/{playlist.id}/items/{it.id}/remove",
                                        class_="mode-form",
                                    )[h.button(type="submit", class_="icon-btn")["✕"]],
                                ],
                            ]
                            for idx, it in enumerate(items)
                        ]
                    ]
                ),
            ],
        ],
    ]
