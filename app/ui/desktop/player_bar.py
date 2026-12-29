"""Panel principal (`/`) de escritorio / terminal de barra (Fase 1)."""

from __future__ import annotations

import htpy as h


def render_player_bar_page(*, counts: dict[str, int], ui_mode: str) -> h.Node:
    """Renderiza el resumen inicial del Panel principal en Fase 1."""
    mode_desc = "4:3 táctil (terminal de barra)" if ui_mode == "4_3_touch" else "16:9 ratón"
    return [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Control de Reproducción"],
                h.p(class_="page-subtitle")[
                    f"Base local operativa en modo {mode_desc}. Streaming y Chromecast en Fase 2."
                ],
            ],
            h.div(class_="header-actions")[
                h.a(href="/library", class_="btn btn-primary")["Ir a Biblioteca"],
                h.a(href="/settings", class_="btn")["Ajustes"],
            ],
        ],
        h.div(class_="stats-grid")[
            h.div(class_="stat-card")[
                h.div(class_="stat-label")["Vídeos listos (cast/)"],
                h.div(class_="stat-value")[str(counts["videos_cast"])],
            ],
            h.div(class_="stat-card")[
                h.div(class_="stat-label")["Anuncios activos (cast/)"],
                h.div(class_="stat-value")[f"{counts['ads_cast_active']} / {counts['ads_cast']}"],
            ],
            h.div(class_="stat-card")[
                h.div(class_="stat-label")["Pendientes en bruto (raw/)"],
                h.div(class_="stat-value")[str(counts["raw_total"])],
            ],
            h.div(class_="stat-card")[
                h.div(class_="stat-label")["Estado de emisión"],
                h.div(class_="stat-value")["Fase 2"],
            ],
        ],
        h.div(class_="panel-grid")[
            h.section(class_="card")[
                h.h3(class_="card-title")["Reproduciendo ahora en Chromecast"],
                h.div(class_="empty-state")[
                    "El control Chromecast (pychromecast + simulador BARCAST_MOCK_CAST=1), "
                    "streaming HTTP Range 206 y el bus Datastar SSE se activarán en la Fase 2."
                ],
            ],
            h.section(class_="card")[
                h.h3(class_="card-title")["Resumen de biblioteca"],
                h.div(class_="kv-list")[
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["Vídeos en emisión"],
                        h.span(class_="kv-val")[str(counts["videos_cast"])],
                    ],
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["Anuncios en emisión"],
                        h.span(class_="kv-val")[str(counts["ads_cast"])],
                    ],
                    h.div(class_="kv-row")[
                        h.span(class_="kv-key")["Archivos por convertir (raw/)"],
                        h.span(class_="kv-val")[str(counts["raw_total"])],
                    ],
                ],
                h.div(class_="header-actions")[
                    h.a(href="/library", class_="btn btn-success")["Explorar y sincronizar"],
                ],
            ],
        ],
    ]
