"""Shell HTML móvil (`/m`): cabecera fija con Ajustes y Bottom Tab Bar (4 pestañas)."""

from __future__ import annotations

import htpy as h

from app.chromecast import ConnectionState

MOBILE_TABS: tuple[tuple[str, str, str, str], ...] = (
    ("player", "/m", "Mando", "▣"),
    ("playlists", "/m/playlists", "Listas", "♫"),
    ("ads", "/m/ads", "Anuncios", "★"),
    ("converter", "/m/converter", "Conversor", "⇄"),
)


def render_mobile_cast_status(conn_state: ConnectionState) -> h.Element:
    """Badge compacto de conexión en cabecera móvil (`#mobile-cast-status`)."""
    connected = conn_state.status == "CONNECTED"
    dot_cls = "m-dot ok" if connected else "m-dot"
    text = conn_state.device_name if connected else "Sin Cast"
    return h.a(id="mobile-cast-status", href="/m/settings", class_="m-status-pill")[
        h.span(class_=dot_cls),
        text,
    ]


def render_mobile_shell(
    *,
    title: str,
    active_tab: str,
    content: h.Node,
    body_signals: str | None = None,
    conn_state: ConnectionState | None = None,
) -> h.Element:
    """Shell móvil 100 % independiente (sin `osk.js`, usa teclado nativo del móvil)."""
    state = conn_state or ConnectionState()
    body_attrs: dict[str, str] = {
        "data-init": f"@get('/m/events?view={active_tab}')",
    }
    if body_signals is not None:
        body_attrs["data-signals"] = body_signals

    settings_cls = "m-settings-btn is-active" if active_tab == "settings" else "m-settings-btn"

    return h.html(lang="es")[
        h.head[
            h.meta(charset="utf-8"),
            h.meta(
                name="viewport",
                content="width=device-width, initial-scale=1, viewport-fit=cover",
            ),
            h.title[f"{title} — BarCast Móvil"],
            h.link(rel="stylesheet", href="/static/mobile.css"),
            h.script(type="module", src="/static/datastar.js"),
        ],
        h.body(**body_attrs)[
            h.header(class_="mobile-header")[
                h.a(href="/m", class_="mobile-brand")[
                    h.span(class_="mobile-brand-mark")["BC"],
                    "BarCast",
                ],
                h.div(class_="mobile-header-right")[
                    render_mobile_cast_status(state),
                    h.a(
                        href="/m/settings",
                        class_=settings_cls,
                        aria_label="Ajustes",
                        title="Ajustes",
                    )["⚙"],
                ],
            ],
            h.main(class_="mobile-main")[content],
            h.div(id="mobile-toast", class_="m-toast-host", aria_live="polite"),
            h.nav(class_="bottom-tab-bar", aria_label="Navegación móvil")[
                *[
                    h.a(
                        href=href,
                        class_="bottom-tab is-active" if key == active_tab else "bottom-tab",
                        aria_current="page" if key == active_tab else None,
                    )[
                        h.span(class_="bottom-tab-icon")[icon],
                        h.span[label],
                    ]
                    for key, href, label, icon in MOBILE_TABS
                ]
            ],
        ],
    ]
