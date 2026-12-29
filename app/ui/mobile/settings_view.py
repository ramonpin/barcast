"""Vista móvil de Ajustes (`/m/settings`)."""

from __future__ import annotations

from urllib.parse import quote

import htpy as h

from app.chromecast import CastDeviceInfo, ConnectionState, build_mobile_url


def _has_device(devices: list[CastDeviceInfo], name: str, ip: str) -> bool:
    return any((name and dev.name == name) or (ip and dev.host == ip) for dev in devices)


def _render_mobile_saved_device_row(saved_name: str, saved_ip: str) -> h.Element:
    q_name = quote(saved_name, safe="")
    q_host = quote(saved_ip, safe="")
    action_url = f"/m/settings/chromecast/connect?name={q_name}&host={q_host}"
    meta = f"Último usado · {saved_ip}" if saved_name and saved_ip else "Último usado"
    return h.div(class_="m-row")[
        h.div(class_="m-row-main")[
            h.span(class_="m-row-title")[saved_name or saved_ip],
            h.span(class_="m-row-meta")[meta],
        ],
        h.button(
            type="button",
            class_="m-btn m-btn-sm m-btn-green",
            **{"data-on:click": f"@post('{action_url}')"},
        )["Reconectar"],
    ]


def render_mobile_chromecast_section(
    conn: ConnectionState,
    devices: list[CastDeviceInfo],
    *,
    is_mock: bool,
    saved_name: str = "",
    saved_ip: str = "",
    message: str = "",
) -> h.Element:
    connected = conn.status == "CONNECTED"
    status_label = f"{conn.device_name} ({conn.host})" if connected else "Desconectado"
    show_saved = (
        not connected
        and bool(saved_name or saved_ip)
        and not _has_device(devices, saved_name, saved_ip)
    )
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
        _render_mobile_saved_device_row(saved_name, saved_ip) if show_saved else None,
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
    return [
        h.div[
            h.h1(class_="m-page-title")["Ajustes Móvil"],
            h.p(class_="m-page-sub")["Chromecast, red local y sincronización."],
        ],
        h.section(class_="m-card")[
            h.span(class_="m-card-title")["Dispositivo Chromecast"],
            render_mobile_chromecast_section(
                conn,
                devices,
                is_mock=is_mock,
                saved_name=settings.get("chromecast_name", ""),
                saved_ip=settings.get("chromecast_ip", ""),
            ),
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
