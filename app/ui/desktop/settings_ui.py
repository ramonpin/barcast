"""Vistas de Anuncios (`/ads`) y Ajustes (`/settings`) para escritorio (Fase 3)."""

from __future__ import annotations

import json
from urllib.parse import quote

import htpy as h

from app.chromecast import (
    CastDeviceInfo,
    ConnectionState,
    build_mobile_url,
    detect_local_ip,
)
from app.database import MediaFile, PlayerStateRow
from app.player import describe_ad_status


def _ads_summary_stats(all_ads: list[MediaFile]) -> tuple[int, int, int]:
    total_count = len(all_ads)
    active_count = sum(1 for item in all_ads if item.active)
    total_weight = sum(item.ad_priority for item in all_ads if item.active)
    return total_count, active_count, total_weight


def _advanced_rules_summary(settings: dict[str, str]) -> str:
    parts: list[str] = []
    if settings.get("ads_shuffle_bag", "1") == "1":
        parts.append("Bolsa barajada")
    if settings.get("ads_skip_short_videos_enabled", "1") == "1":
        parts.append("Sin cortos")
    if settings.get("ads_volume_adjust_enabled", "1") == "1":
        parts.append(f"Vol {settings.get('ads_volume_delta_pct', '-12')}%")
    if settings.get("ads_schedule_enabled", "0") == "1":
        start = settings.get("ads_schedule_start", "18:00")
        end = settings.get("ads_schedule_end", "02:30")
        parts.append(f"Horario {start}–{end}")
    cd_min = settings.get("ads_cooldown_min", "0")
    cd_vid = settings.get("ads_cooldown_videos", "0")
    if cd_min != "0" or cd_vid != "0":
        parts.append("Cooldown")
    return " · ".join(parts) if parts else "Por defecto"


def _render_ad_row(ad: MediaFile, *, total_weight: int) -> h.Element:
    priority_labels = ((1, "Baja"), (2, "Media"), (3, "Alta"))
    dur = (
        f"{int(ad.duration_sec // 60):02d}:{int(ad.duration_sec % 60):02d}"
        if ad.duration_sec is not None
        else "—"
    )
    thumb: h.Node = (
        h.img(src=f"/thumbs/{ad.id}", alt="", class_="media-thumb", loading="lazy")
        if ad.thumbnail_path
        else h.div(class_="media-thumb thumb-placeholder")["★"]
    )
    quota_badge: h.Node = None
    if ad.active and total_weight > 0:
        quota_pct = round((ad.ad_priority / total_weight) * 100)
        quota_badge = h.span(class_="badge badge-cast")[f"~{quota_pct}%"]

    return h.div(class_="kv-row ad-pool-row", data_ad_id=str(ad.id))[
        h.div(class_="media-lead")[
            thumb,
            h.div[
                h.div(class_="kv-key")[ad.title],
                h.div(class_="media-meta")[h.span[dur], quota_badge],
            ],
        ],
        h.div(class_="header-actions")[
            *[
                h.button(
                    type="button",
                    class_="filter-chip is-active" if ad.ad_priority == val else "filter-chip",
                    **{"data-on:click": f"@post('/ads/{ad.id}/priority?priority={val}')"},
                )[label]
                for val, label in priority_labels
            ],
            h.button(
                type="button",
                class_="btn btn-success" if ad.active else "btn",
                **{"data-on:click": f"@post('/ads/{ad.id}/toggle')"},
            )["Activo" if ad.active else "Inactivo"],
            h.button(
                type="button",
                class_="btn btn-amber",
                **{"data-on:click": f"@post('/player/inject-ad?ad_id={ad.id}')"},
            )["★ Inyectar"],
        ],
    ]


def render_ads_pool(
    cast_ads: list[MediaFile],
    *,
    total_count: int | None = None,
    active_count: int | None = None,
    total_weight: int | None = None,
) -> h.Element:
    """Contenedor `#ads-pool-container` parcheable por SSE (sin inputs dentro)."""
    calc_total, calc_active, calc_weight = _ads_summary_stats(cast_ads)
    eff_total = calc_total if total_count is None else total_count
    eff_active = calc_active if active_count is None else active_count
    eff_weight = calc_weight if total_weight is None else total_weight
    return h.div(id="ads-pool-container", class_="form-grid")[
        h.div(class_="media-meta")[
            h.span(class_="badge badge-raw")[
                f"{eff_active} activos / {eff_total} totales · Peso total en bolsa: {eff_weight}"
            ]
        ],
        (
            h.div(class_="empty-state")[
                "No hay anuncios en media/anuncios/cast/ que coincidan con el filtro."
            ]
            if not cast_ads
            else h.div(class_="kv-list ads-pool-list")[
                *[_render_ad_row(ad, total_weight=eff_weight) for ad in cast_ads]
            ]
        ),
    ]


def _ads_chip(label: str, signal: str, value: str) -> h.Element:
    return h.button(
        type="button",
        class_="filter-chip",
        **{
            "data-class:is-active": f"${signal} == '{value}'",
            "data-on:click": f"${signal} = '{value}'; @get('/ads/pool')",
        },
    )[label]


def _render_ads_pool_toolbar() -> h.Element:
    return h.div(class_="ads-toolbar")[
        h.div(class_="catalog-search-row")[
            h.input(
                id="ads-search",
                type="search",
                placeholder="Buscar anuncio...",
                class_="search-input",
                data_osk="text",
                data_bind="adSearch",
                **{"data-on:input__debounce.200ms": "@get('/ads/pool')"},
            ),
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Limpiar búsqueda de anuncios",
                **{"data-on:click": "$adSearch = ''; @get('/ads/pool')"},
            )["✕"],
            h.button(
                type="button",
                class_="icon-btn",
                aria_label="Abrir teclado en pantalla",
                data_osk_trigger="ads-search",
            )["⌨"],
        ],
        h.div(class_="ads-filter-row")[
            _ads_chip("Todos", "adStatusFilter", "all"),
            _ads_chip("Activos", "adStatusFilter", "active"),
            _ads_chip("Inactivos", "adStatusFilter", "inactive"),
            _ads_chip("Todas", "adPriorityFilter", "0"),
            _ads_chip("Alta", "adPriorityFilter", "3"),
            _ads_chip("Media", "adPriorityFilter", "2"),
            _ads_chip("Baja", "adPriorityFilter", "1"),
        ],
        h.div(class_="header-actions")[
            h.button(
                type="button",
                class_="btn btn-success",
                **{"data-on:click": "@post('/ads/bulk-toggle?active=1')"},
            )["Activar todos"],
            h.button(
                type="button",
                class_="btn",
                **{"data-on:click": "@post('/ads/bulk-toggle?active=0')"},
            )["Desactivar todos"],
        ],
    ]


def _numeric_field(
    field_id: str,
    label: str,
    value: str,
    *,
    name: str | None = None,
) -> h.Element:
    return h.div(class_="form-field")[
        h.label(for_=field_id, class_="form-label")[label],
        h.div(class_="search-group")[
            h.input(
                id=field_id,
                name=name or field_id,
                type="text",
                inputmode="numeric",
                class_="text-input",
                value=value,
                aria_label=label,
                data_osk="numeric",
            ),
            h.button(
                type="button",
                class_="icon-btn",
                data_osk_trigger=field_id,
                aria_label="Abrir teclado numérico",
            )["⌨"],
        ],
    ]


def _render_ads_mode_fields(settings: dict[str, str]) -> list[h.Element]:
    return [
        h.div(class_="panel-grid", **{"data-show": "$adMode == 'every_n'"})[
            _numeric_field(
                "ads_every_n",
                "Cada N vídeos (every_n)",
                settings.get("ads_every_n", "3"),
            ),
            _numeric_field(
                "ads_count_per_break",
                "Anuncios por pausa (K)",
                settings.get("ads_count_per_break", "1"),
            ),
        ],
        h.div(style="display: none;", **{"data-show": "$adMode == 'interval_min'"})[
            _numeric_field(
                "ads_interval_min",
                "Intervalo (minutos)",
                settings.get("ads_interval_min", "15"),
            ),
        ],
        h.div(style="display: none;", **{"data-show": "$adMode == 'probability'"})[
            _numeric_field(
                "ads_probability",
                "Probabilidad (%)",
                settings.get("ads_probability", "25"),
            ),
        ],
    ]


def _render_ads_advanced_fold(settings: dict[str, str]) -> h.Element:
    return h.details(class_="advanced-fold")[
        h.summary(class_="advanced-fold-summary")[
            f"Reglas avanzadas · {_advanced_rules_summary(settings)}"
        ],
        h.div(class_="form-grid")[
            h.div(class_="panel-grid")[
                _numeric_field(
                    "ads_cooldown_min",
                    "Cooldown mínimo (min)",
                    settings.get("ads_cooldown_min", "0"),
                ),
                _numeric_field(
                    "ads_cooldown_videos",
                    "Cooldown mínimo (vídeos)",
                    settings.get("ads_cooldown_videos", "0"),
                ),
            ],
            h.label(class_="checkbox-row")[
                h.input(
                    type="checkbox",
                    name="ads_shuffle_bag",
                    value="1",
                    checked=settings.get("ads_shuffle_bag", "1") == "1",
                ),
                "Bolsa barajada (no repetir hasta agotar ciclo ponderado)",
            ],
            h.label(class_="checkbox-row")[
                h.input(
                    type="checkbox",
                    name="ads_skip_short_videos_enabled",
                    value="1",
                    checked=settings.get("ads_skip_short_videos_enabled", "1") == "1",
                ),
                "Evitar anuncios tras vídeos cortos",
            ],
            _numeric_field(
                "ads_short_video_max_sec",
                "Duración mínima de vídeo (seg)",
                settings.get("ads_short_video_max_sec", "120"),
            ),
            h.label(class_="checkbox-row")[
                h.input(
                    type="checkbox",
                    name="ads_volume_adjust_enabled",
                    value="1",
                    checked=settings.get("ads_volume_adjust_enabled", "1") == "1",
                ),
                "Ajustar volumen relativo durante anuncios (restaura al terminar)",
            ],
            _numeric_field(
                "ads_volume_delta_pct",
                "Delta de volumen (% ej. -12)",
                settings.get("ads_volume_delta_pct", "-12"),
            ),
            h.label(class_="checkbox-row")[
                h.input(
                    type="checkbox",
                    name="ads_schedule_enabled",
                    value="1",
                    checked=settings.get("ads_schedule_enabled", "0") == "1",
                ),
                "Restringir a horario comercial (admite cruce de medianoche)",
            ],
            h.div(class_="panel-grid")[
                _numeric_field(
                    "ads_schedule_start",
                    "Inicio (HH:MM)",
                    settings.get("ads_schedule_start", "18:00"),
                ),
                _numeric_field(
                    "ads_schedule_end",
                    "Fin (HH:MM)",
                    settings.get("ads_schedule_end", "02:30"),
                ),
            ],
        ],
    ]


def _render_ads_quick_upload_card(default_image_duration: str) -> h.Element:
    return h.section(class_="card")[
        h.h3(class_="card-title")["Subir anuncio rápido (imagen estática o vídeo)"],
        h.form(
            method="post",
            action="/ads/upload",
            enctype="multipart/form-data",
            class_="inline-form",
        )[
            h.input(
                type="file",
                name="file",
                accept="image/*,video/*",
                class_="text-input",
                required=True,
            ),
            h.div(class_="search-group")[
                h.input(
                    id="ads-upload-image-duration",
                    name="image_duration_sec",
                    type="text",
                    inputmode="numeric",
                    class_="text-input",
                    placeholder=f"Duración imagen ({default_image_duration}s)",
                    aria_label="Duración si es imagen (segundos)",
                    data_osk="numeric",
                ),
                h.button(
                    type="button",
                    class_="icon-btn",
                    data_osk_trigger="ads-upload-image-duration",
                    aria_label="Abrir teclado numérico",
                )["⌨"],
            ],
            h.label(class_="checkbox-row")[
                h.input(type="checkbox", name="auto_process", value="1", checked=True),
                "Procesar automáticamente al subir",
            ],
            h.button(type="submit", class_="btn btn-success")["Subir anuncio"],
        ],
    ]


def render_ads_page(
    *,
    cast_ads: list[MediaFile],
    settings: dict[str, str],
    state: PlayerStateRow,
    saved: bool = False,
    upload_message: str = "",
) -> tuple[str, h.Node]:
    """Devuelve `(signals_json, content)` para el gestor escalable de anuncios `/ads`."""
    active_count = sum(1 for item in cast_ads if item.active)
    mode = settings.get("ads_mode", "every_n")
    status_text = describe_ad_status(settings, state, active_count)
    default_image_duration = settings.get("ads_image_duration_sec", "10")
    signals_json = json.dumps(
        {
            "adMode": mode,
            "adSearch": "",
            "adStatusFilter": "all",
            "adPriorityFilter": "0",
        }
    )

    modes: tuple[tuple[str, str, str], ...] = (
        ("every_n", "Frecuencia fija", "Reproducir K anuncios cada N vídeos."),
        ("interval_min", "Intervalo de tiempo", "Disparar tras X minutos (al terminar vídeo)."),
        ("probability", "Probabilidad aleatoria", "Probabilidad 0–100 % tras cada vídeo."),
        ("manual_only", "Solo manual / bajo demanda", "Desactiva inserciones automáticas."),
    )

    content: list[h.Node] = [
        h.div(class_="page-header")[
            h.div[
                h.h2(class_="page-title")["Gestor de Anuncios"],
                h.p(class_="page-subtitle")[status_text],
            ],
            h.div(class_="header-actions")[
                h.button(
                    type="button",
                    class_="btn btn-amber",
                    **{"data-on:click": "@post('/player/inject-ad')"},
                )["Inyectar anuncio ahora"],
            ],
        ],
        (
            h.div(class_="info-banner", style="border-color: var(--accent-emerald);")[
                "Configuración de anuncios guardada y aplicada en caliente."
            ]
            if saved
            else None
        ),
        (
            h.div(class_="info-banner", style="border-color: var(--accent-emerald);")[
                upload_message
            ]
            if upload_message
            else None
        ),
        _render_ads_quick_upload_card(default_image_duration),
        h.div(class_="panel-grid")[
            h.section(class_="card")[
                h.h3(class_="card-title")["Motor de anuncios"],
                h.form(method="post", action="/ads/settings", class_="form-grid")[
                    h.label(class_="checkbox-row")[
                        h.input(
                            type="checkbox",
                            name="ads_enabled",
                            value="1",
                            checked=settings.get("ads_enabled", "1") == "1",
                        ),
                        "Motor de anuncios habilitado",
                    ],
                    h.div(class_="form-field")[
                        h.span(class_="form-label")["Modo de disparo (excluyente)"],
                        h.div(class_="mode-radio-list")[
                            *[
                                h.label(
                                    class_="radio-card is-active" if mode == val else "radio-card",
                                    **{"data-class:is-active": f"$adMode == '{val}'"},
                                )[
                                    h.input(
                                        type="radio",
                                        name="ads_mode",
                                        value=val,
                                        checked=mode == val,
                                        data_bind="adMode",
                                    ),
                                    h.div[
                                        h.div(class_="kv-key")[title],
                                        h.div(class_="media-meta")[desc],
                                    ],
                                ]
                                for val, title, desc in modes
                            ]
                        ],
                    ],
                    *_render_ads_mode_fields(settings),
                    _render_ads_advanced_fold(settings),
                    h.div[h.button(type="submit", class_="btn btn-primary")["Guardar reglas"]],
                ],
            ],
            h.section(class_="card")[
                h.h3(class_="card-title")["Pool de anuncios (anuncios/cast/)"],
                _render_ads_pool_toolbar(),
                render_ads_pool(cast_ads),
            ],
        ],
    ]
    return signals_json, content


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


def _has_device(devices: list[CastDeviceInfo], name: str, ip: str) -> bool:
    return any((name and dev.name == name) or (ip and dev.host == ip) for dev in devices)


def _render_saved_device_row(saved_name: str, saved_ip: str) -> h.Element:
    q_name = quote(saved_name, safe="")
    q_host = quote(saved_ip, safe="")
    action_url = f"/settings/chromecast/connect?name={q_name}&host={q_host}"
    subtitle = (
        f"Último dispositivo · {saved_ip}"
        if saved_name and saved_ip
        else "Último dispositivo guardado"
    )
    return h.div(class_="kv-row")[
        h.div[
            h.div(class_="kv-key")[saved_name or saved_ip],
            h.div(class_="kv-val")[subtitle],
        ],
        h.button(
            type="button",
            class_="btn btn-primary",
            **{"data-on:click": f"@post('{action_url}')"},
        )["Reconectar"],
    ]


def render_chromecast_section(
    conn: ConnectionState,
    devices: list[CastDeviceInfo],
    *,
    is_mock: bool,
    saved_name: str = "",
    saved_ip: str = "",
    message: str = "",
) -> h.Element:
    """Sección `#chromecast-devices-container` parcheable por SSE."""
    connected = conn.status == "CONNECTED"
    status_label = f"Conectado a {conn.device_name} ({conn.host})" if connected else "Desconectado"
    show_saved = (
        not connected
        and bool(saved_name or saved_ip)
        and not _has_device(devices, saved_name, saved_ip)
    )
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
        _render_saved_device_row(saved_name, saved_ip) if show_saved else None,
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
            render_chromecast_section(
                conn,
                devices,
                is_mock=is_mock,
                saved_name=settings.get("chromecast_name", ""),
                saved_ip=settings.get("chromecast_ip", ""),
            ),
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
                    _numeric_field(
                        "server_port",
                        "Puerto del servidor",
                        settings.get("server_port", "8000"),
                    ),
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
                    _numeric_field(
                        "ui_server_port",
                        "Puerto del servidor (referencia para QR móvil)",
                        settings.get("server_port", "8000"),
                        name="server_port",
                    ),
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
            h.h3(class_="card-title")["Conversor FFmpeg y post-procesado"],
            h.form(method="post", action="/settings/converter", class_="form-grid")[
                h.div(class_="panel-grid")[
                    h.div(class_="form-field")[
                        h.label(for_="converter_max_height", class_="form-label")[
                            "Resolución máxima de salida"
                        ],
                        h.select(
                            id="converter_max_height",
                            name="converter_max_height",
                            class_="select-input",
                        )[
                            h.option(
                                value="1080",
                                selected=settings.get("converter_max_height", "1080") == "1080",
                            )["1080p (Full HD)"],
                            h.option(
                                value="720",
                                selected=settings.get("converter_max_height", "1080") == "720",
                            )["720p (HD)"],
                        ],
                    ],
                    _numeric_field(
                        "converter_crf",
                        "Calidad constante (CRF 18–28)",
                        settings.get("converter_crf", "23"),
                    ),
                    h.div(class_="form-field")[
                        h.label(for_="converter_audio_bitrate", class_="form-label")[
                            "Bitrate de audio AAC estéreo"
                        ],
                        h.select(
                            id="converter_audio_bitrate",
                            name="converter_audio_bitrate",
                            class_="select-input",
                        )[
                            *[
                                h.option(
                                    value=br,
                                    selected=settings.get("converter_audio_bitrate", "192k") == br,
                                )[br]
                                for br in ("128k", "192k", "256k")
                            ]
                        ],
                    ],
                    _numeric_field(
                        "converter_threads",
                        "Hilos FFmpeg (0 = auto)",
                        settings.get("converter_threads", "0"),
                    ),
                    _numeric_field(
                        "ads_image_duration_sec",
                        "Duración por defecto de imágenes (seg, 1–300)",
                        settings.get("ads_image_duration_sec", "10"),
                    ),
                    h.div(class_="form-field")[
                        h.label(for_="raw_post_action", class_="form-label")[
                            "Acción sobre original en raw/ tras completar"
                        ],
                        h.select(
                            id="raw_post_action",
                            name="raw_post_action",
                            class_="select-input",
                        )[
                            h.option(
                                value="move_to_backup",
                                selected=settings.get("raw_post_action", "move_to_backup")
                                == "move_to_backup",
                            )["Mover a backup/"],
                            h.option(
                                value="delete",
                                selected=settings.get("raw_post_action", "move_to_backup")
                                == "delete",
                            )["Eliminar de raw/"],
                        ],
                    ],
                ],
                h.label(class_="checkbox-row")[
                    h.input(
                        type="checkbox",
                        name="converter_auto_process",
                        value="1",
                        checked=settings.get("converter_auto_process", "0") == "1",
                    ),
                    "Procesar automáticamente al subir (por defecto)",
                ],
                h.div[h.button(type="submit", class_="btn btn-primary")["Guardar conversor"],],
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
