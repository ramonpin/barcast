"""Componente de teclado en pantalla (OSK) para modo kiosco 4:3 táctil."""

from __future__ import annotations

import htpy as h


def _key_button(
    label: str,
    *,
    key: str | None = None,
    action: str | None = None,
    extra_class: str = "",
) -> h.Element:
    cls = f"osk-key {extra_class}".strip()
    attrs: dict[str, str] = {"type": "button", "class": cls}
    if action is not None:
        attrs["data-osk-action"] = action
    elif key is not None:
        attrs["data-osk-key"] = key
    else:
        attrs["data-osk-key"] = label
    return h.button(**attrs)[label]


def render_osk() -> h.Element:
    """Renderiza el drawer inferior `#barcast-osk` (QWERTY Español + Numérico)."""
    alpha_layout = h.div(class_="osk-layout", data_osk_layout="alpha")[
        h.div(class_="osk-row")[
            *[_key_button(ch) for ch in "1234567890"],
            _key_button("Borrar", action="backspace", extra_class="osk-key-wide osk-key-muted"),
        ],
        h.div(class_="osk-row")[*[_key_button(ch) for ch in "QWERTYUIOP"]],
        h.div(class_="osk-row")[
            *[_key_button(ch) for ch in "ASDFGHJKLÑ"],
            _key_button("Intro", action="enter", extra_class="osk-key-wide osk-key-accent"),
        ],
        h.div(class_="osk-row")[
            *[_key_button(ch) for ch in "ZXCVBNM"],
            _key_button("."),
            _key_button("-"),
            _key_button("_"),
        ],
        h.div(class_="osk-row")[
            _key_button("123", action="mode-numeric", extra_class="osk-key-wide osk-key-muted"),
            _key_button("Espacio", key=" ", extra_class="osk-key-space"),
            _key_button("Limpiar", action="clear", extra_class="osk-key-wide osk-key-muted"),
            _key_button("Ocultar", action="hide", extra_class="osk-key-wide osk-key-muted"),
        ],
    ]

    numeric_layout = h.div(class_="osk-layout", data_osk_layout="numeric", hidden=True)[
        h.div(class_="osk-row osk-row-numeric")[
            _key_button("7"),
            _key_button("8"),
            _key_button("9"),
            _key_button("Borrar", action="backspace", extra_class="osk-key-muted"),
        ],
        h.div(class_="osk-row osk-row-numeric")[
            _key_button("4"),
            _key_button("5"),
            _key_button("6"),
            _key_button("-"),
        ],
        h.div(class_="osk-row osk-row-numeric")[
            _key_button("1"),
            _key_button("2"),
            _key_button("3"),
            _key_button(":"),
        ],
        h.div(class_="osk-row osk-row-numeric")[
            _key_button("ABC", action="mode-alpha", extra_class="osk-key-muted"),
            _key_button("0"),
            _key_button("."),
            _key_button("Ocultar", action="hide", extra_class="osk-key-accent"),
        ],
    ]

    return h.aside(
        id="barcast-osk",
        class_="osk-drawer",
        aria_label="Teclado en pantalla",
        hidden=True,
    )[
        h.div(class_="osk-header")[
            h.span(class_="osk-target-label", id="osk-target-label")["Teclado táctil"],
            h.button(
                type="button",
                class_="osk-close-btn",
                data_osk_action="hide",
                aria_label="Cerrar teclado",
            )["✕"],
        ],
        alpha_layout,
        numeric_layout,
    ]
