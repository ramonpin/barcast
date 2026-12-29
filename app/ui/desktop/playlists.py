"""Vista de Playlists (`/playlists`) de escritorio (preparada para Fase 3)."""

from __future__ import annotations

import htpy as h

from app.database import MediaFile


def render_playlists_page(*, cast_videos: list[MediaFile]) -> h.Node:
    """Renderiza el estado inicial de Playlists mostrando los vídeos `cast/` disponibles."""
    return [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Playlists"],
                h.p(class_="page-subtitle")[
                    "Gestión de listas de reproducción sobre vídeos listos en videos/cast/."
                ],
            ],
            h.a(href="/library", class_="btn btn-primary")["Gestionar Biblioteca"],
        ],
        h.div(class_="info-banner")[
            "El CRUD completo de playlists, la cola persistida (`playback_queue`) y el motor "
            "de reproducción autónomo con máquina de estados se activarán en la Fase 3."
        ],
        h.section(class_="card")[
            h.h3(class_="card-title")[f"Vídeos disponibles para listas ({len(cast_videos)})"],
            (
                h.div(class_="empty-state")[
                    "No hay vídeos en media/videos/cast/. Añádelos y sincroniza en Biblioteca."
                ]
                if not cast_videos
                else h.div(class_="kv-list")[
                    *[
                        h.div(class_="kv-row")[
                            h.span(class_="kv-key")[item.title],
                            h.span(class_="kv-val")[
                                f"{int(item.duration_sec // 60):02d}:"
                                f"{int(item.duration_sec % 60):02d}"
                                if item.duration_sec is not None
                                else "—"
                            ],
                        ]
                        for item in cast_videos
                    ]
                ]
            ),
        ],
    ]
