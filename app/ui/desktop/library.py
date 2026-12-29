"""Biblioteca de medios (`cast/` y bandejas `raw/`) reorganizada en sub-pestañas."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import htpy as h

from app.database import ConversionJob, MediaFile, MediaPage
from app.scanner import is_image_file
from app.ui.catalog import SORT_OPTIONS, render_az_bar, render_pagination_bar
from app.ui.desktop.converter_ui import build_converter_signals, render_converter_panel

FILTER_OPTIONS: tuple[tuple[str, str], ...] = (
    ("all", "Todos"),
    ("videos_cast", "Vídeos (cast/)"),
    ("ads_cast", "Anuncios (cast/)"),
    ("raw", "Pendientes (raw/)"),
)


def _format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def _format_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _status_badge(item: MediaFile) -> h.Element:
    if item.stage == "cast" and item.format_status == "ready":
        return h.span(class_="badge badge-ready")["Óptimo · Listo"]
    if item.format_status == "ready_to_move":
        return h.span(class_="badge badge-ready")["Mover directo"]
    if item.format_status == "needs_remux":
        return h.span(class_="badge badge-remux")["Remux rápido"]
    if item.format_status == "needs_conversion":
        return h.span(class_="badge badge-convert")["Requiere conversión"]
    if item.format_status == "converting":
        return h.span(class_="badge badge-remux")["Convirtiendo"]
    return h.span(class_="badge badge-error")["Error"]


def _free_disk_label(media_root: str) -> str:
    target = Path(media_root)
    if not target.exists():
        target = Path(".")
    try:
        usage = shutil.disk_usage(target)
        free_gb = usage.free / (1024**3)
        total_gb = usage.total / (1024**3)
        return f"{free_gb:.1f} / {total_gb:.0f} GB"
    except OSError:
        return "—"


def render_library_stats(counts: dict[str, int], media_root: str) -> h.Element:
    """Tarjetas de estadísticas reales en `#library-stats`."""
    return h.div(class_="stats-grid", id="library-stats")[
        h.div(class_="stat-card")[
            h.div(class_="stat-label")["Vídeos en emisión (cast/)"],
            h.div(class_="stat-value")[str(counts["videos_cast"])],
        ],
        h.div(class_="stat-card")[
            h.div(class_="stat-label")["Anuncios en emisión (cast/)"],
            h.div(class_="stat-value")[f"{counts['ads_cast_active']} / {counts['ads_cast']}"],
        ],
        h.div(class_="stat-card")[
            h.div(class_="stat-label")["Pendientes en bruto (raw/)"],
            h.div(class_="stat-value")[str(counts["raw_total"])],
        ],
        h.div(class_="stat-card")[
            h.div(class_="stat-label")["Espacio libre en disco"],
            h.div(class_="stat-value")[_free_disk_label(media_root)],
        ],
    ]


def render_active_job_banner(active_job: ConversionJob | None) -> h.Element:
    """Banner fijo `#library-active-job-banner` visible en todas las sub-pestañas."""
    if active_job is None:
        return h.div(id="library-active-job-banner")
    name = Path(active_job.source_path).name
    eta = f"{active_job.eta_sec}s" if active_job.eta_sec is not None else "—"
    return h.div(id="library-active-job-banner")[
        h.div(class_="card active-job-banner")[
            h.div(class_="card-header-row")[
                h.div[
                    h.span(class_="badge badge-ready")[
                        "CONVERSIÓN ACTIVA · " + active_job.action.upper()
                    ],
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
                h.span[
                    "Velocidad: ",
                    h.strong(**{"data-text": "$convSpeed"})[active_job.speed or "—"],
                ],
                h.span["ETA: ", h.strong(**{"data-text": "$convEta"})[eta]],
            ],
        ]
    ]


def render_raw_tab_count(raw_total: int) -> h.Element:
    """Contador `#library-raw-count` parcheable por SSE en la sub-pestaña Conversor."""
    return h.span(id="library-raw-count", class_="subtab-count")[str(raw_total)]


def _media_row_labels(item: MediaFile) -> tuple[str, str, str]:
    is_raw_image = item.stage == "raw" and is_image_file(Path(item.filepath))
    if is_raw_image:
        return "Anuncio (imagen)", "Imagen estática", "Imagen estática"
    type_label = "Anuncio" if item.media_type == "ad" else "Vídeo"
    codecs = f"{(item.video_codec or '—').upper()} / {(item.audio_codec or 'sin audio').upper()}"
    meta_extra = "faststart" if item.faststart else "sin faststart"
    return type_label, codecs, meta_extra


def _render_media_row(item: MediaFile) -> h.Element:
    stage_label = "EMISIÓN" if item.stage == "cast" else "EN BRUTO"
    stage_cls = "badge badge-cast" if item.stage == "cast" else "badge badge-raw"
    type_label, codecs, meta_extra = _media_row_labels(item)
    resolution = f"{item.width}x{item.height}" if item.width and item.height else "—"
    thumb_el: h.Node = (
        h.img(src=f"/thumbs/{item.id}", alt="", class_="media-thumb", loading="lazy")
        if item.thumbnail_path
        else h.div(class_="media-thumb thumb-placeholder")["▶"]
    )

    # INVARIANTE: los archivos `raw/` nunca muestran acciones de reproducción ni + Cola.
    status_actions: list[h.Node] = [_status_badge(item)]
    if item.stage == "cast":
        status_actions.append(
            h.button(
                type="button",
                class_="btn",
                **{"data-on:click": f"@post('/queue/add/{item.id}')"},
            )["+ Cola"]
        )
        status_actions.append(
            h.button(
                type="button",
                class_="btn btn-success",
                **{"data-on:click": f"@post('/player/play/{item.id}')"},
            )["Reproducir"]
        )

    return h.div(class_="media-row", data_media_id=str(item.id), data_stage=item.stage)[
        h.div(class_="media-lead")[
            thumb_el,
            h.div(class_="media-main")[
                h.span(class_="media-title")[item.title],
                h.div(class_="media-meta")[
                    h.span(class_=stage_cls)[f"{type_label} · {stage_label}"],
                    h.span[_format_mb(item.file_size)],
                    h.span[resolution],
                    h.span[meta_extra],
                ],
            ],
        ],
        h.span(class_="media-duration")[_format_duration(item.duration_sec)],
        h.span(class_="media-codecs")[codecs],
        h.div(class_="media-status-col")[*status_actions],
    ]


def render_media_list(page_data: MediaPage, *, active_letter: str = "") -> h.Element:
    """Contenedor parcheable por SSE `#library-list-container` (sin inputs editables)."""
    return h.div(id="library-list-container", class_="catalog-panel")[
        render_az_bar(
            active_letter=active_letter,
            available_letters=page_data.available_letters,
            letter_signal="letter",
            page_signal="page",
            endpoint="/library/list",
            bar_id="library-az-container",
        ),
        (
            h.div(class_="empty-state")[
                "No se encontraron archivos para este filtro. "
                "Añade vídeos en media/videos/ o media/anuncios/ y pulsa «Sincronizar carpeta»."
            ]
            if not page_data.items
            else h.div(class_="media-table")[*[_render_media_row(item) for item in page_data.items]]
        ),
        render_pagination_bar(
            page=page_data.page,
            total_pages=page_data.total_pages,
            total=page_data.total,
            page_size=page_data.page_size,
            page_signal="page",
            endpoint="/library/list",
        ),
    ]


def _render_subtabs_bar(raw_total: int) -> h.Element:
    return h.div(class_="subtabs-bar", role="tablist", aria_label="Secciones de Biblioteca")[
        h.button(
            type="button",
            class_="subtab-btn",
            **{
                "data-class:is-active": "$libTab == 'catalog'",
                "data-on:click": "$libTab = 'catalog'",
            },
        )["Catálogo (cast/ + raw/)"],
        h.button(
            type="button",
            class_="subtab-btn",
            **{
                "data-class:is-active": "$libTab == 'converter'",
                "data-on:click": "$libTab = 'converter'",
            },
        )["Conversor FFmpeg ", render_raw_tab_count(raw_total)],
        h.button(
            type="button",
            class_="subtab-btn",
            **{
                "data-class:is-active": "$libTab == 'upload'",
                "data-on:click": "$libTab = 'upload'",
            },
        )["Subir archivo"],
    ]


def _render_library_toolbar(search: str, active_filter: str, active_sort: str) -> h.Element:
    # El buscador y los filtros viven FUERA de `#library-list-container`
    # para que patch_elements nunca destruya el foco ni cierre el OSK.
    return h.div(class_="library-toolbar")[
        h.div(class_="search-group")[
            h.input(
                id="library-search",
                type="text",
                class_="text-input",
                placeholder="Buscar vídeo o anuncio...",
                aria_label="Buscar vídeo o anuncio",
                value=search,
                data_osk="text",
                data_bind="search",
                **{"data-on:input__debounce.200ms": "$page = 1; @get('/library/list')"},
            ),
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Limpiar búsqueda",
                **{"data-on:click": "$search = ''; $page = 1; @get('/library/list')"},
            )["✕"],
            h.button(
                type="button",
                class_="icon-btn",
                data_osk_trigger="library-search",
                aria_label="Abrir teclado en pantalla",
                title="Teclado en pantalla",
            )["⌨"],
        ],
        h.div(class_="catalog-controls-row")[
            h.div(class_="filter-group", role="group", aria_label="Filtros")[
                *[
                    h.button(
                        type="button",
                        class_="filter-chip is-active" if key == active_filter else "filter-chip",
                        **{
                            "data-class:is-active": f"$filter === '{key}'",
                            "data-on:click": (
                                f"$filter = '{key}'; $letter = ''; $page = 1; @get('/library/list')"
                            ),
                        },
                    )[label]
                    for key, label in FILTER_OPTIONS
                ]
            ],
            h.select(
                class_="select-input",
                aria_label="Ordenar biblioteca",
                data_bind="sort",
                **{"data-on:change": "$page = 1; @get('/library/list')"},
            )[
                *[
                    h.option(value=val, selected=(val == active_sort))[label]
                    for val, label in SORT_OPTIONS
                ]
            ],
        ],
    ]


def _render_upload_card(auto_process_default: bool, default_image_duration: str) -> h.Element:
    return h.div(style="display: none;", **{"data-show": "$libTab == 'upload'"})[
        h.section(class_="card")[
            h.h3(class_="card-title")["Subir Vídeo o Anuncio (streaming hasta 1 GB)"],
            h.form(
                method="post",
                action="/library/upload",
                enctype="multipart/form-data",
                class_="inline-form",
            )[
                h.select(
                    name="target_type",
                    class_="select-input",
                    aria_label="Destino de subida",
                    data_bind="uploadTarget",
                    required=True,
                )[
                    h.option(value="")["-- Selecciona destino (obligatorio) --"],
                    h.option(value="video")["Vídeo (videos/raw/)"],
                    h.option(value="ad")["Anuncio — vídeo o imagen (anuncios/raw/)"],
                ],
                h.input(type="file", name="file", class_="text-input", required=True),
                h.div(
                    class_="search-group",
                    style="display: none;",
                    **{"data-show": "$uploadTarget == 'ad'"},
                )[
                    h.input(
                        id="upload-image-duration",
                        name="image_duration_sec",
                        type="text",
                        inputmode="numeric",
                        class_="text-input",
                        placeholder=f"Duración imagen ({default_image_duration}s)",
                        aria_label="Duración si es imagen (segundos)",
                        data_osk="numeric",
                    ),
                    h.button(
                        type="button",
                        class_="icon-btn",
                        data_osk_trigger="upload-image-duration",
                        aria_label="Abrir teclado numérico",
                    )["⌨"],
                ],
                h.label(class_="checkbox-row")[
                    h.input(
                        type="checkbox",
                        name="auto_process",
                        value="1",
                        checked=auto_process_default,
                    ),
                    "Procesar automáticamente al subir",
                ],
                h.button(type="submit", class_="btn btn-success")["Subir archivo"],
            ],
        ]
    ]


def render_library_page(
    *,
    page_data: MediaPage,
    raw_items: list[MediaFile],
    counts: dict[str, int],
    media_root: str,
    jobs: list[ConversionJob] | None = None,
    active_job: ConversionJob | None = None,
    auto_process_default: bool = False,
    default_image_duration: str = "10",
    upload_message: str = "",
    search: str = "",
    active_filter: str = "all",
    active_letter: str = "",
    active_sort: str = "title_asc",
) -> tuple[str, h.Node]:
    """Devuelve `(body_signals_json, content)` para la pestaña `/library`."""
    signals = {
        "search": search,
        "filter": active_filter,
        "letter": active_letter,
        "sort": active_sort,
        "page": page_data.page,
        "libTab": "catalog",
        "uploadTarget": "",
        **build_converter_signals(active_job),
    }
    signals_json = json.dumps(signals)
    content: list[h.Node] = [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Biblioteca y Conversor"],
                h.p(class_="page-subtitle")[
                    "Catálogo de emisión (cast/), bandejas en bruto (raw/) y cola FFmpeg."
                ],
            ],
            h.div(class_="header-actions")[
                h.button(
                    type="button",
                    class_="btn btn-primary",
                    **{"data-on:click": "@post('/library/scan')"},
                )["Sincronizar carpeta"],
            ],
        ],
        (
            h.div(class_="info-banner", style="border-color: var(--accent-emerald);")[
                upload_message
            ]
            if upload_message
            else None
        ),
        render_library_stats(counts, media_root),
        render_active_job_banner(active_job),
        _render_subtabs_bar(counts["raw_total"]),
        h.div(**{"data-show": "$libTab == 'catalog'"})[
            h.section(class_="card")[
                h.h3(class_="card-title")["Explorador de medios"],
                _render_library_toolbar(search, active_filter, active_sort),
                render_media_list(page_data, active_letter=active_letter),
            ],
        ],
        h.div(style="display: none;", **{"data-show": "$libTab == 'converter'"})[
            render_converter_panel(raw_items, jobs=jobs, active_job=active_job),
        ],
        _render_upload_card(auto_process_default, default_image_duration),
    ]
    return signals_json, content
