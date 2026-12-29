"""Vista móvil del Conversor (`/m/converter`) — bandeja `raw/` (FFmpeg en Fase 5)."""

from __future__ import annotations

import shutil
from pathlib import Path

import htpy as h

from app.database import MediaFile


def _free_gb(media_root: str) -> str:
    target = Path(media_root)
    if not target.exists():
        target = Path(".")
    try:
        return f"{shutil.disk_usage(target).free / (1024**3):.0f} GB"
    except OSError:
        return "—"


def _action_label(status: str) -> str:
    return {
        "ready_to_move": "Mover directo",
        "needs_remux": "Remux rápido",
        "needs_conversion": "Convertir",
        "converting": "Convirtiendo",
        "error": "Error",
    }.get(status, status)


def render_mobile_converter_content(
    raw_items: list[MediaFile],
    counts: dict[str, int],
    media_root: str,
) -> h.Element:
    """Contenedor `#mobile-converter-content` parcheable por SSE."""
    return h.div(id="mobile-converter-content", class_="m-form")[
        h.div(class_="m-stats")[
            h.div(class_="m-stat")[
                h.div(class_="m-stat-label")["En bruto"],
                h.div(class_="m-stat-val")[str(counts["raw_total"])],
            ],
            h.div(class_="m-stat")[
                h.div(class_="m-stat-label")["Listos cast/"],
                h.div(class_="m-stat-val")[str(counts["total_cast"])],
            ],
            h.div(class_="m-stat")[
                h.div(class_="m-stat-label")["Libre"],
                h.div(class_="m-stat-val")[_free_gb(media_root)],
            ],
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")[f"Pendientes en raw/ ({len(raw_items)})"],
            (
                h.div(class_="m-empty")["No hay archivos pendientes en bruto."]
                if not raw_items
                else h.div(class_="m-list")[
                    *[
                        h.div(class_="m-row")[
                            h.div(class_="m-row-main")[
                                h.span(class_="m-row-title")[item.title],
                                h.span(class_="m-row-meta")[
                                    "Anuncio" if item.media_type == "ad" else "Vídeo",
                                    "·",
                                    item.video_codec or "—",
                                ],
                            ],
                            h.span(
                                class_="m-badge m-badge-err"
                                if item.format_status == "error"
                                else "m-badge m-badge-amber"
                            )[_action_label(item.format_status)],
                        ]
                        for item in raw_items
                    ]
                ]
            ),
        ],
    ]


def render_mobile_converter_page(
    *,
    raw_items: list[MediaFile],
    counts: dict[str, int],
    media_root: str,
) -> h.Node:
    return [
        h.div[
            h.h1(class_="m-page-title")["Conversor de Vídeo"],
            h.p(class_="m-page-sub")["Bandejas raw/ pendientes de optimizar a cast/."],
        ],
        h.button(
            type="button",
            class_="m-btn m-btn-cyan m-btn-block",
            **{"data-on:click": "@post('/m/converter/scan')"},
        )["↻ Sincronizar carpetas"],
        h.div(class_="m-info")[
            "La cola asíncrona FFmpeg con progreso en vivo, cancelación y subida streaming "
            "(Vídeo/Anuncio hasta 1 GB) se activarán en la Fase 5."
        ],
        render_mobile_converter_content(raw_items, counts, media_root),
    ]
