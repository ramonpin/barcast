"""Shell HTML compartido para la interfaz de escritorio / terminal de barra."""

from __future__ import annotations

import htpy as h

from app.chromecast import ConnectionState
from app.ui.desktop.osk import render_osk

UI_MODE_COOKIE = "barcast_ui_mode"
VALID_UI_MODES: tuple[str, str] = ("4_3_touch", "16_9_mouse")

DESKTOP_TABS: tuple[tuple[str, str, str], ...] = (
    ("panel", "/", "Panel"),
    ("playlists", "/playlists", "Playlists"),
    ("library", "/library", "Biblioteca y Conversor"),
    ("ads", "/ads", "Anuncios"),
    ("settings", "/settings", "Ajustes"),
)


def resolve_ui_mode(cookie_value: str | None, settings: dict[str, str]) -> str:
    """Resuelve el modo de pantalla priorizando la cookie del dispositivo."""
    if cookie_value in VALID_UI_MODES:
        return cookie_value
    default_mode = settings.get("default_ui_mode", "4_3_touch")
    if default_mode in VALID_UI_MODES:
        return default_mode
    return "4_3_touch"


def render_topbar_cast_status(conn_state: ConnectionState) -> h.Element:
    """Indicador compacto en cabecera parcheable vía SSE (`#topbar-cast-status`)."""
    connected = conn_state.status == "CONNECTED"
    dot_cls = "status-dot ok" if connected else "status-dot"
    label = f"Chromecast: {conn_state.device_name}" if connected else "Sin Chromecast"
    return h.a(
        id="topbar-cast-status",
        href="/settings#chromecast",
        class_="status-pill",
        title="Gestionar dispositivo Chromecast",
    )[
        h.span(class_=dot_cls),
        label,
    ]


def _mode_button(target_mode: str, label: str, active_mode: str, next_path: str) -> h.Element:
    is_active = target_mode == active_mode
    cls = "mode-btn is-active" if is_active else "mode-btn"
    return h.form(method="post", action="/ui-mode", class_="mode-form")[
        h.input(type="hidden", name="mode", value=target_mode),
        h.input(type="hidden", name="next", value=next_path),
        h.button(type="submit", class_=cls, aria_pressed="true" if is_active else "false")[label],
    ]


def render_desktop_shell(
    *,
    title: str,
    active_tab: str,
    ui_mode: str,
    osk_auto_open: bool,
    current_path: str,
    content: h.Node,
    body_signals: str | None = None,
    conn_state: ConnectionState | None = None,
) -> h.Element:
    """Renderiza el documento HTML completo con navegación de 5 pestañas, SSE y OSK."""
    mode_label = "4:3 Táctil" if ui_mode == "4_3_touch" else "16:9 Ratón"
    state = conn_state or ConnectionState()
    body_attrs: dict[str, str] = {
        "data-init": f"@get('/events?view={active_tab}')",
    }
    if body_signals is not None:
        body_attrs["data-signals"] = body_signals

    return h.html(
        lang="es",
        data_ui_mode=ui_mode,
        data_osk_auto="1" if osk_auto_open else "0",
    )[
        h.head[
            h.meta(charset="utf-8"),
            h.meta(name="viewport", content="width=device-width, initial-scale=1"),
            h.title[f"{title} — BarCast"],
            h.link(rel="stylesheet", href="/static/desktop.css"),
            h.script(type="module", src="/static/datastar.js"),
            h.script(defer=True, src="/static/osk.js"),
        ],
        h.body(**body_attrs)[
            h.header(class_="topbar")[
                h.div(class_="brand")[
                    h.div(class_="brand-icon")["BC"],
                    h.div[
                        h.h1(class_="brand-title")["BarCast"],
                        h.div(class_="brand-sub")["v1.0 · Terminal de Barra"],
                    ],
                ],
                h.div(class_="mode-switcher", role="group", aria_label="Modo de pantalla")[
                    h.span(class_="mode-switcher-label")["MODO"],
                    _mode_button("4_3_touch", "4:3 Táctil", ui_mode, current_path),
                    _mode_button("16_9_mouse", "16:9 Ratón", ui_mode, current_path),
                ],
                h.div(class_="topbar-status")[
                    render_topbar_cast_status(state),
                    h.span["Datastar SSE local · 100 % offline"],
                ],
            ],
            h.nav(class_="tabs-nav", aria_label="Navegación principal")[
                *[
                    h.a(
                        href=href,
                        class_="tab-link is-active" if key == active_tab else "tab-link",
                        aria_current="page" if key == active_tab else None,
                    )[label]
                    for key, href, label in DESKTOP_TABS
                ]
            ],
            h.main(class_="page-main")[content],
            h.footer(class_="statusbar")[
                h.span[f"Modo {mode_label} activo · SQLite3 WAL"],
                h.span["BarCast v1.0"],
            ],
            h.div(id="barcast-toast", class_="toast-host", aria_live="polite"),
            render_osk(),
        ],
    ]
