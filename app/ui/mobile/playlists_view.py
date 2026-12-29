"""Vistas móviles de Listas de Reproducción (`/m/playlists`, `/new`, `/{id}`)."""

from __future__ import annotations

import htpy as h

from app.database import MediaFile, Playlist, PlaylistItem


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


def render_mobile_playlist_editor_page(
    *,
    playlist: Playlist,
    items: list[PlaylistItem],
    cast_videos: list[MediaFile],
    saved: bool = False,
) -> h.Node:
    return [
        h.div[
            h.h1(class_="m-page-title")[playlist.name],
            h.p(class_="m-page-sub")["Edita orden, opciones y vídeos de emisión."],
        ],
        h.div(class_="m-info")["Cambios guardados."] if saved else None,
        h.button(
            type="button",
            class_="m-btn m-btn-cyan m-btn-block",
            **{"data-on:click": f"@post('/m/playlists/{playlist.id}/activate')"},
        )["▶ Reproducir en Sala"],
        h.section(class_="m-card")[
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
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Añadir vídeo (cast/)"],
            (
                h.div(class_="m-empty")["No hay vídeos en videos/cast/."]
                if not cast_videos
                else h.form(
                    method="post",
                    action=f"/m/playlists/{playlist.id}/items",
                    class_="m-form",
                )[
                    h.select(name="media_id", class_="m-select", required=True)[
                        *[h.option(value=str(v.id))[v.title] for v in cast_videos]
                    ],
                    h.button(type="submit", class_="m-btn m-btn-cyan m-btn-block")["+ Añadir"],
                ]
            ),
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")[f"Vídeos ({len(items)})"],
            (
                h.div(class_="m-empty")["Esta playlist está vacía."]
                if not items
                else h.div(class_="m-list")[
                    *[
                        h.div(class_="m-row")[
                            h.div(class_="m-row-main")[
                                h.span(class_="m-row-title")[f"{idx + 1}. {it.media.title}"],
                                h.span(class_="m-row-meta")[_fmt_dur(it.media.duration_sec or 0.0)],
                            ],
                            h.div(class_="m-actions")[
                                h.form(
                                    method="post",
                                    action=(
                                        f"/m/playlists/{playlist.id}/items/{it.id}/move"
                                        "?direction=-1"
                                    ),
                                    class_="m-inline-form",
                                )[h.button(type="submit", class_="m-btn m-btn-sm")["↑"]],
                                h.form(
                                    method="post",
                                    action=(
                                        f"/m/playlists/{playlist.id}/items/{it.id}/move?direction=1"
                                    ),
                                    class_="m-inline-form",
                                )[h.button(type="submit", class_="m-btn m-btn-sm")["↓"]],
                                h.form(
                                    method="post",
                                    action=f"/m/playlists/{playlist.id}/items/{it.id}/remove",
                                    class_="m-inline-form",
                                )[h.button(type="submit", class_="m-btn m-btn-sm")["✕"]],
                            ],
                        ]
                        for idx, it in enumerate(items)
                    ]
                ]
            ),
        ],
        h.form(method="post", action=f"/m/playlists/{playlist.id}/delete")[
            h.button(type="submit", class_="m-btn m-btn-danger m-btn-block")["Eliminar playlist"]
        ],
    ]
