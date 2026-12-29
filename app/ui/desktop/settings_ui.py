"""Vistas de Anuncios (`/ads`) y Ajustes (`/settings`) para escritorio (Fase 2)."""

from __future__ import annotations

from urllib.parse import quote

import htpy as h

from app.chromecast import (
    CastDeviceInfo,
    ConnectionState,
    build_mobile_url,
    detect_local_ip,
)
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


def _render_device_row(dev: CastDeviceInfo, conn: ConnectionState) -> h.Element:
    is_current = (
        conn.status == "CONNECTED" and conn.host == dev.host and conn.device_name == dev.name
    )
    q_name = quote(dev.name, safe="")
    q_host = quote(dev.host, safe="")
    action_url = f"/settings/chromecast/connect?name={q_name}&host={q_host}"
    return h.div(class_="kv-row")[
        h.div[
            h.div(class_="kv-key")[dev.name],
            h.div(class_="kv-val")[f"{dev.host}:{dev.port} · {dev.model_name}"],
        ],
        (
            h.span(class_="badge badge-ready")["Conectado"]
            if is_current
            else h.button(
                type="button",
                class_="btn btn-primary",
                **{"data-on:click": f"@post('{action_url}')"},
            )["Conectar"]
        ),
    ]


def render_chromecast_section(
    conn: ConnectionState,
    devices: list[CastDeviceInfo],
    *,
    is_mock: bool,
    message: str = "",
) -> h.Element:
    """Sección `#chromecast-devices-container` parcheable por SSE."""
    connected = conn.status == "CONNECTED"
    status_label = f"Conectado a {conn.device_name} ({conn.host})" if connected else "Desconectado"
    return h.div(id="chromecast-devices-container", class_="form-grid")[
        h.div(class_="kv-row")[
            h.span(class_="kv-key")["Estado actual"],
            h.div(class_="header-actions")[
                h.span(class_="badge badge-remux")["Modo Simulado"] if is_mock else None,
                h.span(class_="badge badge-ready" if connected else "badge badge-stage")[
                    status_label
                ],
            ],
        ],
        h.div(class_="header-actions")[
            h.button(
                type="button",
                class_="btn btn-primary",
                **{"data-on:click": "@post('/settings/chromecast/discover')"},
            )["Buscar dispositivos"],
            (
                h.button(
                    type="button",
                    class_="btn",
                    **{"data-on:click": "@post('/settings/chromecast/disconnect')"},
                )["Desconectar"]
                if connected
                else None
            ),
        ],
        h.div(class_="info-banner")[message] if message else None,
        (
            h.div(class_="empty-state")[
                "Pulsa «Buscar dispositivos» para descubrir Chromecast disponibles en la LAN."
            ]
            if not devices
            else h.div(class_="kv-list")[*[_render_device_row(dev, conn) for dev in devices]]
        ),
    ]


def render_settings_page(
    *,
    settings: dict[str, str],
    conn: ConnectionState,
    devices: list[CastDeviceInfo],
    is_mock: bool,
    saved: bool = False,
) -> h.Node:
    """Renderiza Ajustes: Chromecast, red/IP anunciada, rutas y preferencias UI/OSK."""
    folder_fields: tuple[tuple[str, str], ...] = (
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
    detected_ip = detect_local_ip(settings.get("chromecast_ip") or None)
    mobile_url = build_mobile_url(settings)

    return [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Ajustes"],
                h.p(class_="page-subtitle")[
                    "Dispositivo Chromecast, red anunciada, rutas de medios y preferencias UI/OSK."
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
        h.section(class_="card", id="chromecast")[
            h.h3(class_="card-title")["Dispositivo Chromecast"],
            render_chromecast_section(conn, devices, is_mock=is_mock),
        ],
        h.div(class_="panel-grid")[
            h.section(class_="card")[
                h.h3(class_="card-title")["Red local e IP anunciada"],
                h.form(method="post", action="/settings/network", class_="form-grid")[
                    h.div(class_="form-field")[
                        h.label(for_="server_advertise_host", class_="form-label")[
                            "IP/host anunciado (vacío = autodetección UDP)"
                        ],
                        h.input(
                            id="server_advertise_host",
                            name="server_advertise_host",
                            type="text",
                            class_="text-input",
                            placeholder=f"Autodetectada: {detected_ip}",
                            value=settings.get("server_advertise_host", ""),
                            aria_label="IP o host anunciado",
                            data_osk="text",
                        ),
                    ],
                    h.div(class_="form-field")[
                        h.label(for_="network_server_port", class_="form-label")[
                            "Puerto del servidor"
                        ],
                        h.div(class_="search-group")[
                            h.input(
                                id="network_server_port",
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
                                data_osk_trigger="network_server_port",
                                aria_label="Abrir teclado numérico",
                            )["⌨"],
                        ],
                    ],
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["URL móvil (QR)"],
                        h.span(class_="kv-val")[mobile_url],
                    ],
                    h.div[h.button(type="submit", class_="btn btn-primary")["Guardar red"],],
                ],
            ],
            h.section(class_="card")[
                h.h3(class_="card-title")["Interfaz y teclado en pantalla (OSK)"],
                h.form(method="post", action="/settings/ui", class_="form-grid")[
                    h.div(class_="form-field")[
                        h.label(for_="default_ui_mode", class_="form-label")[
                            "Modo de pantalla por defecto (si no hay cookie)"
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
        ],
        h.section(class_="card")[
            h.h3(class_="card-title")["Carpetas configuradas"],
            h.form(method="post", action="/settings/folders", class_="form-grid")[
                *[
                    h.div(class_="form-field")[
                        h.label(for_=key, class_="form-label")[label],
                        h.input(
                            id=key,
                            name=key,
                            type="text",
                            class_="text-input",
                            value=settings.get(key, ""),
                            data_osk="text",
                        ),
                    ]
                    for label, key in folder_fields
                ],
                h.div[h.button(type="submit", class_="btn btn-primary")["Guardar rutas"],],
            ],
        ],
    ]
