"""Panel del conversor FFmpeg (`raw/` → `cast/`): progreso SSE y cancelación."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import htpy as h

from app.database import ConversionJob, MediaFile
from app.scanner import is_image_file


def _raw_action_label(status: str, *, is_image: bool = False) -> str:
    if is_image and status == "needs_conversion":
        return "Imagen → MP4"
    return {
        "ready_to_move": "Mover directo",
        "needs_remux": "Remux rápido",
        "needs_conversion": "Convertir a H.264",
        "converting": "Convirtiendo",
        "error": "Error de lectura",
    }.get(status, status)


def _job_status_badge(status: str) -> h.Element:
    cls_map = {
        "queued": "badge badge-stage",
        "running": "badge badge-remux",
        "done": "badge badge-ready",
        "failed": "badge badge-error",
        "cancelled": "badge badge-error",
    }
    lbl_map = {
        "queued": "En espera",
        "running": "Procesando",
        "done": "Completado",
        "failed": "Error",
        "cancelled": "Cancelado",
    }
    return h.span(class_=cls_map.get(status, "badge badge-stage"))[lbl_map.get(status, status)]


def build_converter_signals(active_job: ConversionJob | None) -> dict[str, Any]:
    """Señales ligeras del trabajo de conversión activo para `patch_signals`."""
    if active_job is None:
        return {
            "convActive": False,
            "convProgress": 0,
            "convSpeed": "—",
            "convEta": "—",
            "convTitle": "",
        }
    eta_text = f"{active_job.eta_sec}s" if active_job.eta_sec is not None else "Calculando..."
    return {
        "convActive": True,
        "convProgress": active_job.progress,
        "convSpeed": active_job.speed or "—",
        "convEta": eta_text,
        "convTitle": Path(active_job.source_path).name,
    }


def _render_active_job_card(active_job: ConversionJob | None) -> h.Node:
    if active_job is None:
        return None
    name = Path(active_job.source_path).name
    return h.div(class_="card", style="border-color: var(--accent-emerald);")[
        h.div(class_="card-header-row")[
            h.div[
                h.span(class_="badge badge-ready")["ACTIVO · " + active_job.action.upper()],
                " ",
                h.strong[name],
            ],
            h.button(
                type="button",
                class_="btn btn-amber",
                **{"data-on:click": f"@post('/converter/jobs/{active_job.id}/cancel')"},
            )["Cancelar"],
        ],
        h.div(class_="progress-row")[
            h.div(class_="progress-track")[
                h.div(
                    class_="progress-fill",
                    **{"data-attr:style": "'width: ' + $convProgress + '%'"},
                )
            ],
            h.span(class_="progress-times", **{"data-text": "$convProgress + '%'"})[
                f"{active_job.progress}%"
            ],
        ],
        h.div(class_="media-meta")[
            h.span["Velocidad: ", h.strong(**{"data-text": "$convSpeed"})[active_job.speed or "—"]],
            h.span[
                "ETA: ",
                h.strong(**{"data-text": "$convEta"})[
                    f"{active_job.eta_sec}s" if active_job.eta_sec is not None else "—"
                ],
            ],
        ],
    ]


def _render_duration_stepper(item: MediaFile) -> h.Element:
    secs = int(round(item.duration_sec)) if item.duration_sec and item.duration_sec > 0 else 10
    return h.div(class_="duration-stepper")[
        h.button(
            type="button",
            class_="icon-btn",
            aria_label="Restar 5 segundos",
            **{"data-on:click": f"@post('/converter/media/{item.id}/duration?delta=-5')"},
        )["−5s"],
        h.span(class_="duration-stepper-val")[f"{secs}s"],
        h.button(
            type="button",
            class_="icon-btn",
            aria_label="Sumar 5 segundos",
            **{"data-on:click": f"@post('/converter/media/{item.id}/duration?delta=5')"},
        )["+5s"],
    ]


def _raw_row_display(item: MediaFile, *, is_img: bool) -> tuple[str, str, list[h.Node]]:
    if is_img:
        dur = (
            f"{int(round(item.duration_sec))}s"
            if item.duration_sec is not None and item.duration_sec > 0
            else "—"
        )
        return dur, "IMAGEN · ANUNCIO · EN BRUTO", [h.span["Imagen estática"]]
    dur = (
        f"{int(item.duration_sec // 60):02d}:{int(item.duration_sec % 60):02d}"
        if item.duration_sec is not None
        else "—"
    )
    type_lbl = "ANUNCIO · EN BRUTO" if item.media_type == "ad" else "VÍDEO · EN BRUTO"
    return dur, type_lbl, [h.span[item.video_codec or "—"], h.span[item.audio_codec or "sin audio"]]


def _render_raw_row(item: MediaFile) -> h.Element:
    is_img = is_image_file(Path(item.filepath))
    dur, type_lbl, meta_tail = _raw_row_display(item, is_img=is_img)
    res = f"{item.width}x{item.height}" if item.width and item.height else "Res. desc."
    badge_cls = "badge badge-error" if item.format_status == "error" else "badge badge-convert"
    can_act = item.format_status not in {"error", "converting"}
    stepper: h.Node = _render_duration_stepper(item) if (is_img and can_act) else None
    process_btn: h.Node = (
        h.button(
            type="button",
            class_="btn btn-amber",
            **{"data-on:click": f"@post('/converter/process/{item.id}')"},
        )["Procesar"]
        if can_act
        else None
    )
    # Invariante: ningún archivo raw/ muestra + Cola ni Reproducir
    return h.div(class_="media-row", data_media_id=str(item.id))[
        h.div(class_="media-main")[
            h.span(class_="media-title")[item.title],
            h.div(class_="media-meta")[
                h.span(class_="badge badge-raw")[type_lbl],
                *meta_tail,
            ],
        ],
        h.span(class_="media-duration")[dur],
        h.span(class_="media-codecs")[res],
        h.div(class_="media-status-col")[
            h.span(class_=badge_cls)[_raw_action_label(item.format_status, is_image=is_img)],
            stepper,
            process_btn,
        ],
    ]


def _render_jobs_history(job_list: list[ConversionJob]) -> h.Node:
    if not job_list:
        return None
    return h.div(class_="kv-list")[
        h.h3(class_="card-title")["Cola e historial de trabajos"],
        *[
            h.div(class_="kv-row")[
                h.div[
                    h.div(class_="kv-key")[Path(job.source_path).name],
                    h.div(class_="media-meta")[
                        f"{job.action} · {job.progress}%",
                        f" · {job.error_msg}" if job.error_msg else None,
                    ],
                ],
                h.div(class_="header-actions")[
                    _job_status_badge(job.status),
                    (
                        h.button(
                            type="button",
                            class_="btn",
                            **{"data-on:click": f"@post('/converter/jobs/{job.id}/cancel')"},
                        )["Cancelar"]
                        if job.status in {"queued", "running"}
                        else None
                    ),
                ],
            ]
            for job in job_list[:10]
        ],
    ]


def render_converter_panel(
    raw_items: list[MediaFile],
    jobs: list[ConversionJob] | None = None,
    active_job: ConversionJob | None = None,
) -> h.Element:
    """Contenedor `#converter-panel` parcheable vía SSE (sin inputs editables)."""
    process_all_btn: h.Node = (
        h.button(
            type="button",
            class_="btn btn-primary",
            **{"data-on:click": "@post('/converter/process-all')"},
        )["Procesar todos"]
        if raw_items
        else None
    )
    raw_body: h.Node = (
        h.div(class_="empty-state")["No hay archivos pendientes en las bandejas raw/."]
        if not raw_items
        else h.div(class_="media-table")[*[_render_raw_row(item) for item in raw_items]]
    )
    return h.section(class_="card", id="converter-panel")[
        h.div(class_="card-header-row")[
            h.h2(class_="card-title")["Conversor FFmpeg (raw/ → cast/)"],
            process_all_btn,
        ],
        _render_active_job_card(active_job),
        raw_body,
        _render_jobs_history(jobs or []),
    ]
