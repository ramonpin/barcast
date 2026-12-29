"""Vista móvil del Conversor (`/m/converter`): FFmpeg, progreso SSE y subidas."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import htpy as h

from app.database import ConversionJob, MediaFile
from app.scanner import is_image_file
from app.ui.desktop.converter_ui import build_converter_signals


def _free_gb(media_root: str) -> str:
    target = Path(media_root)
    if not target.exists():
        target = Path(".")
    try:
        return f"{shutil.disk_usage(target).free / (1024**3):.0f} GB"
    except OSError:
        return "—"


def _action_label(status: str, *, is_image: bool = False) -> str:
    if is_image and status == "needs_conversion":
        return "Imagen → MP4"
    return {
        "ready_to_move": "Mover directo",
        "needs_remux": "Remux rápido",
        "needs_conversion": "Convertir",
        "converting": "Convirtiendo",
        "error": "Error",
    }.get(status, status)


def _render_mobile_raw_row(item: MediaFile) -> h.Element:
    is_img = is_image_file(Path(item.filepath))
    dur_secs = int(round(item.duration_sec)) if item.duration_sec and item.duration_sec > 0 else 10
    type_name = "Anuncio" if item.media_type == "ad" else "Vídeo"
    meta_text = (
        f"Anuncio · Imagen · {dur_secs}s"
        if is_img
        else f"{type_name} · {_action_label(item.format_status)}"
    )
    can_act = item.format_status not in {"error", "converting"}
    actions: list[h.Node] = []
    if is_img and can_act:
        actions.extend(
            [
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm",
                    aria_label="Restar 5 segundos",
                    **{"data-on:click": f"@post('/m/converter/media/{item.id}/duration?delta=-5')"},
                )["−5s"],
                h.button(
                    type="button",
                    class_="m-btn m-btn-sm",
                    aria_label="Sumar 5 segundos",
                    **{"data-on:click": f"@post('/m/converter/media/{item.id}/duration?delta=5')"},
                )["+5s"],
            ]
        )
    if can_act:
        actions.append(
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-amber-outline",
                **{"data-on:click": f"@post('/m/converter/process/{item.id}')"},
            )["Procesar"]
        )
    elif item.format_status == "error":
        actions.append(h.span(class_="m-badge m-badge-err")["Error"])

    return h.div(class_="m-row")[
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[item.title],
            h.span(class_="m-row-meta")[meta_text],
        ],
        h.div(class_="m-actions")[*actions],
    ]


def _render_active_job(active_job: ConversionJob | None) -> h.Node:
    if active_job is None:
        return None
    name = Path(active_job.source_path).name
    return h.section(class_="m-card m-card-active")[
        h.div(class_="m-card-header")[
            h.span(class_="m-badge m-badge-ok")["PROCESANDO · " + active_job.action.upper()],
            h.span(class_="m-time", **{"data-text": "$convProgress + '%'"})[
                f"{active_job.progress}%"
            ],
        ],
        h.div(class_="m-row-title")[name],
        h.div(class_="m-progress-track")[
            h.div(
                class_="m-progress-fill",
                **{"data-attr:style": "'width: ' + $convProgress + '%'"},
            )
        ],
        h.div(class_="m-row-meta")[
            h.span["Vel: ", h.strong(**{"data-text": "$convSpeed"})[active_job.speed or "—"]],
            h.span[
                "ETA: ",
                h.strong(**{"data-text": "$convEta"})[
                    f"{active_job.eta_sec}s" if active_job.eta_sec is not None else "—"
                ],
            ],
        ],
        h.button(
            type="button",
            class_="m-btn m-btn-danger m-btn-block",
            **{"data-on:click": f"@post('/m/converter/jobs/{active_job.id}/cancel')"},
        )["Cancelar"],
    ]


def render_mobile_converter_content(
    raw_items: list[MediaFile],
    counts: dict[str, int],
    media_root: str,
    jobs: list[ConversionJob] | None = None,
    active_job: ConversionJob | None = None,
) -> h.Element:
    """Contenedor `#mobile-converter-content` parcheable por SSE."""
    job_list = jobs or []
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
        _render_active_job(active_job),
        h.section(class_="m-card")[
            h.div(class_="m-card-header")[
                h.span(class_="m-card-title")[f"Pendientes en raw/ ({len(raw_items)})"],
                (
                    h.button(
                        type="button",
                        class_="m-btn m-btn-sm m-btn-amber-outline",
                        **{"data-on:click": "@post('/m/converter/process-all')"},
                    )["Procesar todos"]
                    if raw_items
                    else None
                ),
            ],
            (
                h.div(class_="m-empty")["No hay archivos pendientes en bruto."]
                if not raw_items
                else h.div(class_="m-list")[*[_render_mobile_raw_row(item) for item in raw_items]]
            ),
        ],
        (
            h.section(class_="m-card")[
                h.span(class_="m-card-title")["Cola de trabajos"],
                h.div(class_="m-list")[
                    *[
                        h.div(class_="m-row")[
                            h.div(class_="m-row-main")[
                                h.span(class_="m-row-title")[Path(job.source_path).name],
                                h.span(class_="m-row-meta")[
                                    f"{job.action} · {job.status} · {job.progress}%"
                                ],
                            ],
                            (
                                h.button(
                                    type="button",
                                    class_="m-btn m-btn-sm m-btn-danger",
                                    **{
                                        "data-on:click": (
                                            f"@post('/m/converter/jobs/{job.id}/cancel')"
                                        )
                                    },
                                )["✕"]
                                if job.status in {"queued", "running"}
                                else None
                            ),
                        ]
                        for job in job_list[:8]
                    ]
                ],
            ]
            if job_list
            else None
        ),
    ]


def render_mobile_converter_page(
    *,
    raw_items: list[MediaFile],
    counts: dict[str, int],
    media_root: str,
    jobs: list[ConversionJob] | None = None,
    active_job: ConversionJob | None = None,
    auto_process_default: bool = False,
    default_image_duration: str = "10",
    upload_message: str = "",
) -> tuple[str, h.Node]:
    signals = build_converter_signals(active_job)
    signals["mUploadTarget"] = ""
    signals_json = json.dumps(signals)
    content: list[h.Node] = [
        h.div[
            h.h1(class_="m-page-title")["Conversor de Vídeo"],
            h.p(class_="m-page-sub")["Sube en streaming y optimiza raw/ → cast/."],
        ],
        h.div(class_="m-info")[upload_message] if upload_message else None,
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Subir desde el móvil (máx. 1 GB)"],
            h.form(
                method="post",
                action="/m/converter/upload",
                enctype="multipart/form-data",
                class_="m-form",
            )[
                h.div(class_="m-field")[
                    h.label(class_="m-label")["Destino (obligatorio)"],
                    h.select(
                        name="target_type",
                        class_="m-select",
                        data_bind="mUploadTarget",
                        required=True,
                    )[
                        h.option(value="")["-- Selecciona destino --"],
                        h.option(value="video")["Vídeo (videos/raw/)"],
                        h.option(value="ad")["Anuncio — vídeo o imagen (anuncios/raw/)"],
                    ],
                ],
                h.input(type="file", name="file", class_="m-input", required=True),
                h.div(
                    class_="m-field",
                    style="display: none;",
                    **{"data-show": "$mUploadTarget == 'ad'"},
                )[
                    h.label(class_="m-label")["Duración si es imagen (seg, opcional)"],
                    h.input(
                        name="image_duration_sec",
                        type="text",
                        inputmode="numeric",
                        class_="m-input",
                        placeholder=f"Por defecto: {default_image_duration}s",
                    ),
                ],
                h.label(class_="m-check")[
                    h.input(
                        type="checkbox",
                        name="auto_process",
                        value="1",
                        checked=auto_process_default,
                    ),
                    "Procesar automáticamente al subir",
                ],
                h.button(type="submit", class_="m-btn m-btn-green m-btn-block")["Subir archivo"],
            ],
        ],
        h.button(
            type="button",
            class_="m-btn m-btn-cyan m-btn-block",
            **{"data-on:click": "@post('/m/converter/scan')"},
        )["↻ Sincronizar carpetas"],
        render_mobile_converter_content(
            raw_items,
            counts,
            media_root,
            jobs=jobs,
            active_job=active_job,
        ),
    ]
    return signals_json, content
