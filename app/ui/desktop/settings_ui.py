"""Vistas de Anuncios (`/ads`) y Ajustes (`/settings`) para escritorio (Fase 1)."""

from __future__ import annotations

import htpy as h

from app.database import MediaFile


def render_ads_page(*, cast_ads: list[MediaFile], settings: dict[str, str]) -> h.Node:
    """Renderiza el pool de anuncios escaneados y la configuración en lectura."""
    active_count = sum(1 for item in cast_ads if item.active)
    return [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Anuncios"],
                h.p(class_="page-subtitle")[
                    "Pool independiente de anuncios en media/anuncios/cast/."
                ],
            ],
            h.a(href="/library", class_="btn btn-primary")["Ir a Biblioteca"],
        ],
        h.div(class_="info-banner")[
            "La edición en caliente del motor de anuncios (4 modos, prioridad, bolsa barajada, "
            "cooldown, horario comercial y ajuste de volumen) se activará en la Fase 3."
        ],
        h.div(class_="panel-grid")[
            h.section(class_="card")[
                h.h3(class_="card-title")["Configuración actual (solo lectura)"],
                h.div(class_="kv-list")[
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["Motor habilitado"],
                        h.span(class_="kv-val")[
                            "Sí" if settings.get("ads_enabled") == "1" else "No"
                        ],
                    ],
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["Modo activo"],
                        h.span(class_="kv-val")[settings.get("ads_mode", "every_n")],
                    ],
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["Frecuencia"],
                        h.span(class_="kv-val")[
                            f"{settings.get('ads_count_per_break', '1')} cada "
                            f"{settings.get('ads_every_n', '3')} vídeos"
                        ],
                    ],
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["Horario comercial"],
                        h.span(class_="kv-val")[
                            f"{settings.get('ads_schedule_start', '18:00')} – "
                            f"{settings.get('ads_schedule_end', '02:30')}"
                        ],
                    ],
                ],
            ],
            h.section(class_="card")[
                h.h3(class_="card-title")[
                    f"Pool de anuncios en cast/ ({active_count} activos / {len(cast_ads)})"
                ],
                (
                    h.div(class_="empty-state")[
                        "No hay anuncios en media/anuncios/cast/. "
                        "Añade archivos y sincroniza desde Biblioteca."
                    ]
                    if not cast_ads
                    else h.div(class_="kv-list")[
                        *[
                            h.div(class_="kv-row")[
                                h.span(class_="kv-key")[item.title],
                                h.span(class_="kv-val")[f"Prioridad {item.ad_priority}"],
                            ]
                            for item in cast_ads
                        ]
                    ]
                ),
            ],
        ],
    ]


def render_settings_page(*, settings: dict[str, str], saved: bool = False) -> h.Node:
    """Renderiza Ajustes: rutas configuradas y preferencias de interfaz/OSK."""
    folder_keys: tuple[tuple[str, str], ...] = (
        ("Vídeos — raw/", "videos_raw_folder"),
        ("Vídeos — cast/", "videos_cast_folder"),
        ("Vídeos — backup/", "videos_backup_folder"),
        ("Anuncios — raw/", "ads_raw_folder"),
        ("Anuncios — cast/", "ads_cast_folder"),
        ("Anuncios — backup/", "ads_backup_folder"),
        ("Miniaturas JPG", "thumbnails_folder"),
    )

    default_mode = settings.get("default_ui_mode", "4_3_touch")
    osk_auto = settings.get("osk_auto_open", "1") == "1"

    return [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Ajustes"],
                h.p(class_="page-subtitle")[
                    "Preferencias de interfaz, teclado en pantalla y rutas de medios."
                ],
            ],
        ],
        (
            h.div(class_="info-banner", style="border-color: var(--accent-emerald);")[
                "Preferencias guardadas correctamente en SQLite3."
            ]
            if saved
            else None
        ),
        h.div(class_="panel-grid")[
            h.section(class_="card")[
                h.h3(class_="card-title")["Interfaz, OSK y puerto"],
                h.form(method="post", action="/settings/ui", class_="form-grid")[
                    h.div(class_="form-field")[
                        h.label(for_="default_ui_mode", class_="form-label")[
                            "Modo de pantalla por defecto (si el navegador no tiene cookie)"
                        ],
                        h.select(
                            id="default_ui_mode",
                            name="default_ui_mode",
                            class_="select-input",
                        )[
                            h.option(
                                value="4_3_touch",
                                selected=default_mode == "4_3_touch",
                            )["4:3 Táctil (Terminal de barra)"],
                            h.option(
                                value="16_9_mouse",
                                selected=default_mode == "16_9_mouse",
                            )["16:9 Ratón (Panorámico)"],
                        ],
                    ],
                    h.div(class_="form-field")[
                        h.label(for_="server_port", class_="form-label")[
                            "Puerto del servidor (referencia para QR móvil)"
                        ],
                        h.div(class_="search-group")[
                            h.input(
                                id="server_port",
                                name="server_port",
                                type="text",
                                inputmode="numeric",
                                class_="text-input",
                                value=settings.get("server_port", "8000"),
                                aria_label="Puerto del servidor",
                                data_osk="numeric",
                            ),
                            h.button(
                                type="button",
                                class_="icon-btn",
                                data_osk_trigger="server_port",
                                aria_label="Abrir teclado numérico",
                            )["⌨"],
                        ],
                    ],
                    h.label(class_="checkbox-row")[
                        h.input(
                            type="checkbox",
                            name="osk_auto_open",
                            value="1",
                            checked=osk_auto,
                        ),
                        "Abrir teclado en pantalla automáticamente en modo 4:3 táctil",
                    ],
                    h.div[
                        h.button(type="submit", class_="btn btn-primary")["Guardar preferencias"],
                    ],
                ],
            ],
            h.section(class_="card")[
                h.h3(class_="card-title")["Carpetas configuradas y Chromecast"],
                h.div(class_="kv-list")[
                    *[
                        h.div(class_="kv-row")[
                            h.span(class_="kv-key")[label],
                            h.span(class_="kv-val")[settings.get(key, "")],
                        ]
                        for label, key in folder_keys
                    ]
                ],
                h.div(class_="info-banner")[
                    "El descubrimiento y selección de Chromecast, IP anunciada y "
                    "parámetros avanzados de FFmpeg se integrarán en las Fases 2 y 5."
                ],
            ],
        ],
    ]
