"""Vista móvil escalable de control de anuncios (`/m/ads`)."""

from __future__ import annotations

import json

import htpy as h

from app.database import MediaFile, PlayerStateRow
from app.player import describe_ad_status


def _mobile_ads_stats(all_ads: list[MediaFile]) -> tuple[int, int, int]:
    total_count = len(all_ads)
    active_count = sum(1 for ad in all_ads if ad.active)
    total_weight = sum(ad.ad_priority for ad in all_ads if ad.active)
    return total_count, active_count, total_weight


def _render_mobile_ad_row(ad: MediaFile, *, total_weight: int) -> h.Element:
    labels = ((1, "Baja"), (2, "Media"), (3, "Alta"))
    quota_badge: h.Node = None
    if ad.active and total_weight > 0:
        quota_pct = round((ad.ad_priority / total_weight) * 100)
        quota_badge = h.span(class_="m-badge m-badge-cyan")[f"~{quota_pct}%"]
    return h.div(class_="m-row", data_ad_id=str(ad.id))[
        h.div(class_="m-row-main")[
            h.div(class_="m-row-meta")[
                h.span(class_="m-row-title")[ad.title],
                quota_badge,
            ],
            h.div(class_="m-actions")[
                *[
                    h.button(
                        type="button",
                        class_="m-chip is-active" if ad.ad_priority == val else "m-chip",
                        **{"data-on:click": (f"@post('/m/ads/{ad.id}/priority?priority={val}')")},
                    )[lbl]
                    for val, lbl in labels
                ],
            ],
        ],
        h.div(class_="m-actions")[
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-green" if ad.active else "m-btn m-btn-sm",
                **{"data-on:click": f"@post('/m/ads/{ad.id}/toggle')"},
            )["ON" if ad.active else "OFF"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-amber-outline",
                **{"data-on:click": f"@post('/m/player/inject-ad?ad_id={ad.id}')"},
            )["★"],
        ],
    ]


def render_mobile_ads_pool(
    cast_ads: list[MediaFile],
    *,
    total_count: int | None = None,
    active_count: int | None = None,
    total_weight: int | None = None,
) -> h.Element:
    """Contenedor `#mobile-ads-pool` parcheable por SSE (sin inputs dentro)."""
    calc_total, calc_active, calc_weight = _mobile_ads_stats(cast_ads)
    eff_total = calc_total if total_count is None else total_count
    eff_active = calc_active if active_count is None else active_count
    eff_weight = calc_weight if total_weight is None else total_weight
    return h.div(id="mobile-ads-pool", class_="m-list")[
        h.span(class_="m-row-meta")[
            f"{eff_active} activos / {eff_total} totales · Peso: {eff_weight}"
        ],
        (
            h.div(class_="m-empty")["No hay anuncios que coincidan."]
            if not cast_ads
            else [_render_mobile_ad_row(ad, total_weight=eff_weight) for ad in cast_ads]
        ),
    ]


def _m_chip(label: str, signal: str, value: str) -> h.Element:
    return h.button(
        type="button",
        class_="m-chip",
        **{
            "data-class:is-active": f"${signal} == '{value}'",
            "data-on:click": f"${signal} = '{value}'; @get('/m/ads/pool')",
        },
    )[label]


def _render_mobile_ads_toolbar() -> h.Element:
    return h.div(class_="m-catalog-toolbar")[
        h.input(
            id="mobile-ads-search",
            type="search",
            placeholder="Buscar anuncio...",
            class_="m-input",
            data_bind="mAdSearch",
            **{"data-on:input__debounce.200ms": "@get('/m/ads/pool')"},
        ),
        h.div(class_="m-ads-chips-row")[
            _m_chip("Todos", "mAdStatusFilter", "all"),
            _m_chip("Activos", "mAdStatusFilter", "active"),
            _m_chip("Inactivos", "mAdStatusFilter", "inactive"),
            _m_chip("Todas", "mAdPriorityFilter", "0"),
            _m_chip("Alta", "mAdPriorityFilter", "3"),
            _m_chip("Media", "mAdPriorityFilter", "2"),
            _m_chip("Baja", "mAdPriorityFilter", "1"),
        ],
        h.div(class_="m-bulk-actions")[
            h.button(
                type="button",
                class_="m-btn m-btn-sm m-btn-green",
                **{"data-on:click": "@post('/m/ads/bulk-toggle?active=1')"},
            )["Activar todos"],
            h.button(
                type="button",
                class_="m-btn m-btn-sm",
                **{"data-on:click": "@post('/m/ads/bulk-toggle?active=0')"},
            )["Desactivar todos"],
        ],
    ]


def _render_mobile_ads_rules_form(settings: dict[str, str]) -> h.Element:
    mode = settings.get("ads_mode", "every_n")
    modes = (
        ("every_n", "Frecuencia fija"),
        ("interval_min", "Intervalo de tiempo"),
        ("probability", "Probabilidad aleatoria"),
        ("manual_only", "Solo manual"),
    )
    return h.form(method="post", action="/m/ads/settings", class_="m-form")[
        h.label(class_="m-check")[
            h.input(
                type="checkbox",
                name="ads_enabled",
                value="1",
                checked=settings.get("ads_enabled", "1") == "1",
            ),
            "Motor de anuncios habilitado",
        ],
        *[
            h.label(
                class_="m-radio-card is-active" if mode == val else "m-radio-card",
                **{"data-class:is-active": f"$mAdMode == '{val}'"},
            )[
                h.input(
                    type="radio",
                    name="ads_mode",
                    value=val,
                    checked=mode == val,
                    data_bind="mAdMode",
                ),
                lbl,
            ]
            for val, lbl in modes
        ],
        h.div(class_="m-grid-2", **{"data-show": "$mAdMode == 'every_n'"})[
            h.div(class_="m-field")[
                h.label(class_="m-label")["Cada N vídeos"],
                h.input(
                    name="ads_every_n",
                    type="text",
                    inputmode="numeric",
                    class_="m-input",
                    value=settings.get("ads_every_n", "3"),
                ),
            ],
            h.div(class_="m-field")[
                h.label(class_="m-label")["Anuncios/pausa"],
                h.input(
                    name="ads_count_per_break",
                    type="text",
                    inputmode="numeric",
                    class_="m-input",
                    value=settings.get("ads_count_per_break", "1"),
                ),
            ],
        ],
        h.div(
            class_="m-field",
            style="display: none;",
            **{"data-show": "$mAdMode == 'interval_min'"},
        )[
            h.label(class_="m-label")["Intervalo (min)"],
            h.input(
                name="ads_interval_min",
                type="text",
                inputmode="numeric",
                class_="m-input",
                value=settings.get("ads_interval_min", "15"),
            ),
        ],
        h.div(
            class_="m-field",
            style="display: none;",
            **{"data-show": "$mAdMode == 'probability'"},
        )[
            h.label(class_="m-label")["Probabilidad (%)"],
            h.input(
                name="ads_probability",
                type="text",
                inputmode="numeric",
                class_="m-input",
                value=settings.get("ads_probability", "25"),
            ),
        ],
        _render_mobile_ads_advanced_fold(settings),
        h.button(type="submit", class_="m-btn m-btn-green m-btn-block")["Guardar cambios"],
    ]


def _render_mobile_ads_advanced_fold(settings: dict[str, str]) -> h.Element:
    return h.details(class_="m-queue-fold")[
        h.summary(class_="m-queue-fold-summary")["Reglas avanzadas"],
        h.div(class_="m-form")[
            h.div(class_="m-grid-2")[
                h.div(class_="m-field")[
                    h.label(class_="m-label")["Cooldown (min)"],
                    h.input(
                        name="ads_cooldown_min",
                        type="text",
                        inputmode="numeric",
                        class_="m-input",
                        value=settings.get("ads_cooldown_min", "0"),
                    ),
                ],
                h.div(class_="m-field")[
                    h.label(class_="m-label")["Cooldown (vídeos)"],
                    h.input(
                        name="ads_cooldown_videos",
                        type="text",
                        inputmode="numeric",
                        class_="m-input",
                        value=settings.get("ads_cooldown_videos", "0"),
                    ),
                ],
            ],
            h.label(class_="m-check")[
                h.input(
                    type="checkbox",
                    name="ads_shuffle_bag",
                    value="1",
                    checked=settings.get("ads_shuffle_bag", "1") == "1",
                ),
                "Bolsa barajada (sin repetir)",
            ],
            h.label(class_="m-check")[
                h.input(
                    type="checkbox",
                    name="ads_skip_short_videos_enabled",
                    value="1",
                    checked=settings.get("ads_skip_short_videos_enabled", "1") == "1",
                ),
                "Evitar en vídeos cortos",
            ],
            h.div(class_="m-grid-2")[
                h.div(class_="m-field")[
                    h.label(class_="m-label")["Mín. vídeo (seg)"],
                    h.input(
                        name="ads_short_video_max_sec",
                        type="text",
                        inputmode="numeric",
                        class_="m-input",
                        value=settings.get("ads_short_video_max_sec", "120"),
                    ),
                ],
                h.div(class_="m-field")[
                    h.label(class_="m-label")["Delta vol. (%)"],
                    h.input(
                        name="ads_volume_delta_pct",
                        type="text",
                        inputmode="numeric",
                        class_="m-input",
                        value=settings.get("ads_volume_delta_pct", "-12"),
                    ),
                ],
            ],
            h.label(class_="m-check")[
                h.input(
                    type="checkbox",
                    name="ads_volume_adjust_enabled",
                    value="1",
                    checked=settings.get("ads_volume_adjust_enabled", "1") == "1",
                ),
                "Ajustar volumen en anuncios",
            ],
            h.label(class_="m-check")[
                h.input(
                    type="checkbox",
                    name="ads_schedule_enabled",
                    value="1",
                    checked=settings.get("ads_schedule_enabled", "0") == "1",
                ),
                "Solo horario comercial",
            ],
            h.div(class_="m-grid-2")[
                h.div(class_="m-field")[
                    h.label(class_="m-label")["Inicio"],
                    h.input(
                        name="ads_schedule_start",
                        type="text",
                        class_="m-input",
                        value=settings.get("ads_schedule_start", "18:00"),
                    ),
                ],
                h.div(class_="m-field")[
                    h.label(class_="m-label")["Fin"],
                    h.input(
                        name="ads_schedule_end",
                        type="text",
                        class_="m-input",
                        value=settings.get("ads_schedule_end", "02:30"),
                    ),
                ],
            ],
        ],
    ]


def _render_mobile_ads_upload_form(default_image_duration: str) -> h.Element:
    return h.form(
        method="post",
        action="/m/ads/upload",
        enctype="multipart/form-data",
        class_="m-form",
    )[
        h.div(class_="m-field")[
            h.label(class_="m-label")["Imagen estática o vídeo"],
            h.input(
                type="file",
                name="file",
                accept="image/*,video/*",
                class_="m-input",
                required=True,
            ),
        ],
        h.div(class_="m-field")[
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
            h.input(type="checkbox", name="auto_process", value="1", checked=True),
            "Procesar automáticamente al subir",
        ],
        h.button(type="submit", class_="m-btn m-btn-green m-btn-block")["Subir anuncio"],
    ]


def render_mobile_ads_page(
    *,
    cast_ads: list[MediaFile],
    settings: dict[str, str],
    state: PlayerStateRow,
    saved: bool = False,
    upload_message: str = "",
) -> tuple[str, h.Node]:
    """Devuelve `(signals_json, content)` para `/m/ads` con pestañas Pool/Reglas/Subir."""
    active_count = sum(1 for ad in cast_ads if ad.active)
    status_text = describe_ad_status(settings, state, active_count)
    mode = settings.get("ads_mode", "every_n")
    default_image_duration = settings.get("ads_image_duration_sec", "10")
    signals_json = json.dumps(
        {
            "mAdsTab": "pool",
            "mAdMode": mode,
            "mAdSearch": "",
            "mAdStatusFilter": "all",
            "mAdPriorityFilter": "0",
        }
    )

    content: list[h.Node] = [
        h.div[
            h.h1(class_="m-page-title")["Control de Anuncios"],
            h.p(class_="m-page-sub")[status_text],
        ],
        h.div(class_="m-info")["Reglas guardadas en caliente."] if saved else None,
        h.div(class_="m-info")[upload_message] if upload_message else None,
        h.button(
            type="button",
            class_="m-btn m-btn-amber m-btn-block",
            **{"data-on:click": "@post('/m/player/inject-ad')"},
        )["★ Inyectar anuncio (al terminar vídeo)"],
        h.div(class_="m-segmented m-segmented-3", role="tablist")[
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mAdsTab == 'pool'",
                    "data-on:click": "$mAdsTab = 'pool'",
                },
            )["Pool de anuncios"],
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mAdsTab == 'rules'",
                    "data-on:click": "$mAdsTab = 'rules'",
                },
            )["Reglas del motor"],
            h.button(
                type="button",
                class_="m-seg-btn",
                **{
                    "data-class:is-active": "$mAdsTab == 'upload'",
                    "data-on:click": "$mAdsTab = 'upload'",
                },
            )["Subir"],
        ],
        h.section(class_="m-card", **{"data-show": "$mAdsTab == 'pool'"})[
            _render_mobile_ads_toolbar(),
            render_mobile_ads_pool(cast_ads),
        ],
        h.section(
            class_="m-card",
            style="display: none;",
            **{"data-show": "$mAdsTab == 'rules'"},
        )[_render_mobile_ads_rules_form(settings),],
        h.section(
            class_="m-card",
            style="display: none;",
            **{"data-show": "$mAdsTab == 'upload'"},
        )[_render_mobile_ads_upload_form(default_image_duration)],
    ]
    return signals_json, content
