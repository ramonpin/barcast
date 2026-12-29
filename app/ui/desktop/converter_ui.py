"""Panel inferior del conversor FFmpeg (vista previa de bandeja `raw/` en Fase 1)."""

from __future__ import annotations

import htpy as h

from app.database import MediaFile


def _raw_action_label(status: str) -> str:
    return {
        "ready_to_move": "Mover directo",
        "needs_remux": "Remux rápido",
        "needs_conversion": "Convertir a H.264",
        "converting": "Convirtiendo",
        "error": "Error de lectura",
    }.get(status, status)


def render_converter_panel(raw_items: list[MediaFile]) -> h.Element:
    """Renderiza el resumen de la bandeja `raw/` pendiente de procesado."""
    return h.section(class_="card", id="converter-preview-panel")[
        h.h2(class_="card-title")["Conversor FFmpeg (raw/ → cast/)"],
        h.div(class_="info-banner")[
            "La cola asíncrona de conversión FFmpeg, progreso en vivo y subida streaming "
            "se activarán en la Fase 5. Aquí se muestra la clasificación detectada por el escáner."
        ],
        (
            h.div(class_="empty-state")["No hay archivos pendientes en las bandejas raw/."]
            if not raw_items
            else h.div(class_="media-table")[
                *[
                    h.div(class_="media-row")[
                        h.div(class_="media-main")[
                            h.span(class_="media-title")[item.title],
                            h.div(class_="media-meta")[
                                h.span(class_="badge badge-raw")[
                                    "ANUNCIO · EN BRUTO"
                                    if item.media_type == "ad"
                                    else "VÍDEO · EN BRUTO"
                                ],
                                h.span[item.video_codec or "—"],
                                h.span[item.audio_codec or "sin audio"],
                            ],
                        ],
                        h.span(class_="media-duration")[
                            f"{int(item.duration_sec // 60):02d}:{int(item.duration_sec % 60):02d}"
                            if item.duration_sec is not None
                            else "—"
                        ],
                        h.span(class_="media-codecs")[
                            f"{item.width}x{item.height}"
                            if item.width and item.height
                            else "Res. desc."
                        ],
                        h.div(class_="media-status-col")[
                            h.span(
                                class_="badge badge-error"
                                if item.format_status == "error"
                                else "badge badge-convert"
                            )[_raw_action_label(item.format_status)]
                        ],
                    ]
                    for item in raw_items
                ]
            ]
        ),
    ]
