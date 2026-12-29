"""Vista móvil de control de anuncios (`/m/ads`)."""

from __future__ import annotations

import htpy as h

from app.database import MediaFile, PlayerStateRow
from app.player import describe_ad_status


def render_mobile_ads_pool(cast_ads: list[MediaFile]) -> h.Element:
    """Contenedor `#mobile-ads-pool` parcheable por SSE."""
    active_count = sum(1 for ad in cast_ads if ad.active)
    labels = ((1, "Baja"), (2, "Media"), (3, "Alta"))
    return h.div(id="mobile-ads-pool", class_="m-list")[
        h.span(class_="m-row-meta")[f"{active_count} activos de {len(cast_ads)} en cast/"],
        (
            h.div(class_="m-empty")["No hay anuncios en media/anuncios/cast/."]
            if not cast_ads
            else [
                h.div(class_="m-row")[
                    h.div(class_="m-row-main")[
                        h.span(class_="m-row-title")[ad.title],
                        h.div(class_="m-actions")[
                            *[
                                h.button(
                                    type="button",
                                    class_="m-chip is-active"
                                    if ad.ad_priority == val
                                    else "m-chip",
                                    **{
                                        "data-on:click": (
                                            f"@post('/m/ads/{ad.id}/priority?priority={val}')"
                                        )
                                    },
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
                for ad in cast_ads
            ]
        ),
    ]


def render_mobile_ads_page(
    *,
    cast_ads: list[MediaFile],
    settings: dict[str, str],
    state: PlayerStateRow,
    saved: bool = False,
) -> h.Node:
    active_count = sum(1 for ad in cast_ads if ad.active)
    status_text = describe_ad_status(settings, state, active_count)
    mode = settings.get("ads_mode", "every_n")
    modes = (
        ("every_n", "Frecuencia fija"),
        ("interval_min", "Intervalo de tiempo"),
        ("probability", "Probabilidad aleatoria"),
        ("manual_only", "Solo manual"),
    )

    return [
        h.div[
            h.h1(class_="m-page-title")["Control de Anuncios"],
            h.p(class_="m-page-sub")[status_text],
        ],
        h.div(class_="m-info")["Reglas guardadas en caliente."] if saved else None,
        h.button(
            type="button",
            class_="m-btn m-btn-amber m-btn-block",
            **{"data-on:click": "@post('/m/player/inject-ad')"},
        )["★ Inyectar anuncio (al terminar vídeo)"],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Reglas del motor"],
            h.form(method="post", action="/m/ads/settings", class_="m-form")[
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
                    h.label(class_="m-radio-card is-active" if mode == val else "m-radio-card")[
                        h.input(type="radio", name="ads_mode", value=val, checked=mode == val),
                        lbl,
                    ]
                    for val, lbl in modes
                ],
                h.div(class_="m-grid-2")[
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
                    h.div(class_="m-field")[
                        h.label(class_="m-label")["Intervalo (min)"],
                        h.input(
                            name="ads_interval_min",
                            type="text",
                            inputmode="numeric",
                            class_="m-input",
                            value=settings.get("ads_interval_min", "15"),
                        ),
                    ],
                    h.div(class_="m-field")[
                        h.label(class_="m-label")["Probabilidad (%)"],
                        h.input(
                            name="ads_probability",
                            type="text",
                            inputmode="numeric",
                            class_="m-input",
                            value=settings.get("ads_probability", "25"),
                        ),
                    ],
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
                h.button(type="submit", class_="m-btn m-btn-green m-btn-block")["Guardar cambios"],
            ],
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Pool de anuncios (cast/)"],
            render_mobile_ads_pool(cast_ads),
        ],
    ]
