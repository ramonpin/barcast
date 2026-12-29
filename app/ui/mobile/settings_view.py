"""Vista móvil de Ajustes (`/m/settings`)."""

from __future__ import annotations

from urllib.parse import quote

import htpy as h

from app.chromecast import (
    CastDeviceInfo,
    ConnectionState,
    build_mobile_url,
    build_receiver_url,
)


def render_mobile_chromecast_section(
    conn: ConnectionState,
    devices: list[CastDeviceInfo],
    *,
    is_mock: bool,
    message: str = "",
) -> h.Element:
    connected = conn.status == "CONNECTED"
    status_label = f"{conn.device_name} ({conn.host})" if connected else "Desconectado"
    return h.div(id="mobile-chromecast-section", class_="m-form")[
        h.div(class_="m-row")[
            h.div(class_="m-row-main")[
                h.span(class_="m-row-title")[status_label],
                h.span(class_="m-row-meta")["Modo simulado" if is_mock else "pychromecast LAN"],
            ],
            h.span(class_="m-badge m-badge-ok" if connected else "m-badge m-badge-amber")[
                "Conectado" if connected else "Off"
            ],
        ],
        h.div(class_="m-grid-2")[
            h.button(
                type="button",
                class_="m-btn m-btn-cyan",
                **{"data-on:click": "@post('/m/settings/chromecast/discover')"},
            )["Buscar"],
            (
                h.button(
                    type="button",
                    class_="m-btn",
                    **{"data-on:click": "@post('/m/settings/chromecast/disconnect')"},
                )["Desconectar"]
                if connected
                else h.span()
            ),
        ],
        h.div(class_="m-info")[message] if message else None,
        (
            h.div(class_="m-list")[
                *[
                    h.div(class_="m-row")[
                        h.div(class_="m-row-main")[
                            h.span(class_="m-row-title")[dev.name],
                            h.span(class_="m-row-meta")[f"{dev.host}:{dev.port}"],
                        ],
                        h.button(
                            type="button",
                            class_="m-btn m-btn-sm m-btn-green",
                            **{
                                "data-on:click": (
                                    "@post('/m/settings/chromecast/connect"
                                    f"?name={quote(dev.name, safe='')}"
                                    f"&host={quote(dev.host, safe='')}')"
                                )
                            },
                        )["Conectar"],
                    ]
                    for dev in devices
                ]
            ]
            if devices
            else None
        ),
    ]


def render_mobile_settings_page(
    *,
    settings: dict[str, str],
    conn: ConnectionState,
    devices: list[CastDeviceInfo],
    is_mock: bool,
) -> h.Node:
    mobile_url = build_mobile_url(settings)
    receiver_url = build_receiver_url(settings)
    return [
        h.div[
            h.h1(class_="m-page-title")["Ajustes Móvil"],
            h.p(class_="m-page-sub")["Chromecast, red local y sincronización."],
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Dispositivo Chromecast"],
            render_mobile_chromecast_section(conn, devices, is_mock=is_mock),
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Receptor Cast personalizado"],
            h.form(method="post", action="/m/settings/receiver", class_="m-form")[
                h.div(class_="m-row")[
                    h.span(class_="m-row-meta")["URL /receiver"],
                    h.span(class_="m-row-title")[receiver_url],
                ],
                h.input(
                    name="chromecast_app_id",
                    type="text",
                    class_="m-input",
                    placeholder="App ID (vacío = CC1AD845)",
                    value=settings.get("chromecast_app_id", ""),
                    aria_label="Application ID del receptor personalizado",
                ),
                h.button(type="submit", class_="m-btn m-btn-cyan m-btn-block")["Guardar receptor"],
            ],
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Servidor y carpetas"],
            h.div(class_="m-row")[
                h.span(class_="m-row-meta")["URL móvil (QR)"],
                h.span(class_="m-row-title")[mobile_url],
            ],
            h.button(
                type="button",
                class_="m-btn m-btn-cyan m-btn-block",
                **{"data-on:click": "@post('/m/converter/scan')"},
            )["↻ Sincronizar carpetas"],
            h.a(href="/", class_="m-btn m-btn-block")["Cambiar a vista Escritorio"],
        ],
    ]
