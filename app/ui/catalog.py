"""Helpers compartidos de catálogo paginado, barra A–Z, ventana de cola y toasts."""

from __future__ import annotations

import itertools
from collections.abc import Mapping
from dataclasses import dataclass

import htpy as h
from fastapi import Request

from app.database import PlaylistItem, QueueItem

DESKTOP_PAGE_SIZE = 25
MOBILE_PAGE_SIZE = 20
QUEUE_DEFAULT_WINDOW = 25

AZ_LETTERS: tuple[str, ...] = (
    "#",
    "A",
    "B",
    "C",
    "D",
    "E",
    "F",
    "G",
    "H",
    "I",
    "J",
    "K",
    "L",
    "M",
    "N",
    "Ñ",
    "O",
    "P",
    "Q",
    "R",
    "S",
    "T",
    "U",
    "V",
    "W",
    "X",
    "Y",
    "Z",
)

SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("title_asc", "A → Z"),
    ("title_desc", "Z → A"),
    ("newest", "Recientes"),
    ("duration_desc", "Más largos"),
    ("duration_asc", "Más cortos"),
)

VALID_SORTS = frozenset(key for key, _ in SORT_OPTIONS)
VALID_LETTERS = frozenset(AZ_LETTERS)
_VALID_TOAST_KINDS = frozenset({"success", "info", "error"})
_TOAST_SEQ = itertools.count(1)


@dataclass(slots=True, frozen=True)
class CatalogQuery:
    """Parámetros saneados para consultar un catálogo paginado."""

    search: str
    filter_val: str
    letter: str
    sort: str
    page: int
    hide_added: bool = False


@dataclass(slots=True, frozen=True)
class QueueWindow:
    """Ventana acotada de la cola activa (`played`, `visible` y resumen restante)."""

    played: list[QueueItem]
    visible: list[QueueItem]
    remaining_count: int
    remaining_duration_sec: float
    total_duration_sec: float


@dataclass(slots=True, frozen=True)
class PlaylistItemsPage:
    """Página de ítems de una playlist con totales y duración global."""

    items: list[PlaylistItem]
    total_all: int
    total_filtered: int
    total_duration_sec: float
    page: int
    page_size: int
    total_pages: int


def paginate_playlist_items(
    items: list[PlaylistItem],
    *,
    search: str = "",
    page: int = 1,
    page_size: int = DESKTOP_PAGE_SIZE,
) -> PlaylistItemsPage:
    """Filtra por título y pagina una lista de `PlaylistItem`."""
    total_all = len(items)
    total_duration_sec = sum(float(it.media.duration_sec or 0.0) for it in items)
    needle = search.strip().lower()
    filtered = [it for it in items if needle in it.media.title.lower()] if needle else items
    safe_page_size = max(1, page_size)
    total_filtered = len(filtered)
    total_pages = max(1, (total_filtered + safe_page_size - 1) // safe_page_size)
    safe_page = max(1, min(page, total_pages))
    offset = (safe_page - 1) * safe_page_size
    return PlaylistItemsPage(
        items=filtered[offset : offset + safe_page_size],
        total_all=total_all,
        total_filtered=total_filtered,
        total_duration_sec=total_duration_sec,
        page=safe_page,
        page_size=safe_page_size,
        total_pages=total_pages,
    )


def _read_raw_value(
    request: Request,
    signals: Mapping[str, object] | None,
    key: str,
    fallback_key: str | None = None,
) -> object | None:
    if isinstance(signals, Mapping) and key in signals and signals[key] is not None:
        return signals[key]
    val = request.query_params.get(key)
    if val is not None:
        return val
    if fallback_key is not None:
        return request.query_params.get(fallback_key)
    return None


def _parse_page(raw: object | None) -> int:
    if raw is None:
        return 1
    try:
        return max(1, int(str(raw).strip()))
    except ValueError:
        return 1


def _parse_flag(raw: object | None) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def extract_catalog_query(
    request: Request,
    signals: Mapping[str, object] | None,
    *,
    search_key: str = "search",
    filter_key: str = "filter",
    letter_key: str = "letter",
    sort_key: str = "sort",
    page_key: str = "page",
    hide_added_key: str | None = None,
    valid_filters: frozenset[str] = frozenset({"all"}),
    default_filter: str = "all",
    default_sort: str = "title_asc",
) -> CatalogQuery:
    """Extrae y sanea búsqueda, filtro, letra A–Z, ordenación y página desde señales o query."""
    raw_search = _read_raw_value(request, signals, search_key, fallback_key="search")
    search = str(raw_search).strip() if raw_search is not None else ""

    raw_filter = _read_raw_value(request, signals, filter_key, fallback_key="filter")
    candidate_filter = str(raw_filter).strip() if raw_filter is not None else default_filter
    filter_val = candidate_filter if candidate_filter in valid_filters else default_filter

    raw_letter = _read_raw_value(request, signals, letter_key, fallback_key="letter")
    candidate_letter = str(raw_letter).strip().upper() if raw_letter is not None else ""
    letter = candidate_letter if candidate_letter in VALID_LETTERS else ""

    raw_sort = _read_raw_value(request, signals, sort_key, fallback_key="sort")
    candidate_sort = str(raw_sort).strip() if raw_sort is not None else default_sort
    sort = candidate_sort if candidate_sort in VALID_SORTS else default_sort

    page = _parse_page(_read_raw_value(request, signals, page_key, fallback_key="page"))
    hide_added = (
        _parse_flag(_read_raw_value(request, signals, hide_added_key, fallback_key="hide_added"))
        if hide_added_key
        else False
    )
    return CatalogQuery(
        search=search,
        filter_val=filter_val,
        letter=letter,
        sort=sort,
        page=page,
        hide_added=hide_added,
    )


def format_duration_compact(seconds: float) -> str:
    """Formatea una duración en segundos como `Xh YYm` o `Xm YYs`."""
    total = max(0, int(round(seconds)))
    if total >= 3600:
        hours, rem = divmod(total, 3600)
        mins = rem // 60
        return f"{hours}h {mins:02d}m"
    mins, secs = divmod(total, 60)
    return f"{mins}m {secs:02d}s"


def _az_button(
    *,
    label: str,
    value: str,
    is_active: bool,
    is_empty: bool,
    letter_signal: str,
    page_signal: str,
    endpoint: str,
    btn_cls: str,
) -> h.Element:
    classes = [btn_cls]
    if is_active:
        classes.append("is-active")
    if is_empty and not is_active:
        classes.append("is-empty")
    return h.button(
        type="button",
        class_=" ".join(classes),
        disabled=is_empty and not is_active,
        aria_pressed="true" if is_active else "false",
        **{
            "data-on:click": f"${letter_signal} = '{value}'; ${page_signal} = 1; @get('{endpoint}')"
        },
    )[label]


def render_az_bar(
    *,
    active_letter: str,
    available_letters: tuple[str, ...],
    letter_signal: str,
    page_signal: str,
    endpoint: str,
    mobile: bool = False,
    bar_id: str | None = None,
) -> h.Element:
    """Renderiza la barra rápida A–Z (`Todas`, `#`, `A`..`Z` con `Ñ`)."""
    bar_cls = "m-az-bar" if mobile else "az-bar"
    btn_cls = "m-az-btn" if mobile else "az-btn"
    available_set = set(available_letters)
    norm_active = active_letter.strip().upper()
    attrs: dict[str, str] = {"class_": bar_cls, "role": "group", "aria_label": "Filtro A–Z"}
    if bar_id:
        attrs["id"] = bar_id

    buttons: list[h.Node] = [
        _az_button(
            label="Todas",
            value="",
            is_active=norm_active == "",
            is_empty=False,
            letter_signal=letter_signal,
            page_signal=page_signal,
            endpoint=endpoint,
            btn_cls=btn_cls,
        )
    ]
    for ltr in AZ_LETTERS:
        buttons.append(
            _az_button(
                label=ltr,
                value=ltr,
                is_active=norm_active == ltr,
                is_empty=ltr not in available_set,
                letter_signal=letter_signal,
                page_signal=page_signal,
                endpoint=endpoint,
                btn_cls=btn_cls,
            )
        )
    return h.div(**attrs)[buttons]


def render_pagination_bar(
    *,
    page: int,
    total_pages: int,
    total: int,
    page_size: int,
    page_signal: str,
    endpoint: str,
    mobile: bool = False,
) -> h.Element:
    """Renderiza el resumen `Mostrando X–Y de Z` y botones Anterior/Siguiente."""
    safe_total_pages = max(1, total_pages)
    safe_page = max(1, min(page, safe_total_pages))
    if total <= 0:
        summary = "Sin resultados"
    else:
        start = (safe_page - 1) * page_size + 1
        end = min(total, safe_page * page_size)
        summary = f"Mostrando {start}–{end} de {total}"

    bar_cls = "m-pagination-bar" if mobile else "pagination-bar"
    btn_cls = "m-btn" if mobile else "btn"
    prev_page = max(1, safe_page - 1)
    next_page = min(safe_total_pages, safe_page + 1)

    return h.div(class_=bar_cls)[
        h.span(class_="m-pagination-info" if mobile else "pagination-info")[summary],
        h.div(class_="m-pagination-controls" if mobile else "pagination-controls")[
            h.button(
                type="button",
                class_=btn_cls,
                disabled=safe_page <= 1,
                **{"data-on:click": f"${page_signal} = {prev_page}; @get('{endpoint}')"},
            )["← Anterior"],
            h.span(class_="m-pagination-page" if mobile else "pagination-page")[
                f"Pág. {safe_page} / {safe_total_pages}"
            ],
            h.button(
                type="button",
                class_=btn_cls,
                disabled=safe_page >= safe_total_pages,
                **{"data-on:click": f"${page_signal} = {next_page}; @get('{endpoint}')"},
            )["Siguiente →"],
        ],
    ]


def render_toast(
    message: str,
    *,
    kind: str = "success",
    mobile: bool = False,
) -> h.Element:
    """Renderiza el contenedor toast parcheable por SSE con ID secuencial único."""
    safe_kind = kind if kind in _VALID_TOAST_KINDS else "success"
    seq = next(_TOAST_SEQ)
    host_id = "mobile-toast" if mobile else "barcast-toast"
    host_cls = "m-toast-host" if mobile else "toast-host"
    card_cls = f"m-toast-card m-toast-{safe_kind}" if mobile else f"toast-card toast-{safe_kind}"
    close_cls = "m-toast-close" if mobile else "toast-close"

    return h.div(id=host_id, class_=host_cls, aria_live="polite")[
        h.div(id=f"{host_id}-item-{seq}", class_=card_cls, role="status")[
            h.span(class_="m-toast-msg" if mobile else "toast-msg")[message],
            h.button(
                type="button",
                class_=close_cls,
                aria_label="Cerrar notificación",
                onclick="this.parentElement.remove()",
            )["✕"],
        ]
    ]


def slice_queue_window(
    queue: list[QueueItem],
    current_item_id: int | None,
    limit: int = QUEUE_DEFAULT_WINDOW,
) -> QueueWindow:
    """Divide la cola en `played`, `visible` (actual + `limit`) y duración restante."""
    current_idx = 0
    has_current = False
    if current_item_id is not None:
        for idx, item in enumerate(queue):
            if item.id == current_item_id:
                current_idx = idx
                has_current = True
                break

    played = queue[:current_idx]
    upcoming = queue[current_idx:]
    if limit <= 0:
        visible = upcoming
    else:
        max_items = (1 + limit) if has_current else limit
        visible = upcoming[:max_items]

    remaining_count = max(0, len(upcoming) - len(visible))
    remaining_duration_sec = sum(float(it.media.duration_sec or 0.0) for it in upcoming)
    total_duration_sec = sum(float(it.media.duration_sec or 0.0) for it in queue)
    return QueueWindow(
        played=played,
        visible=visible,
        remaining_count=remaining_count,
        remaining_duration_sec=remaining_duration_sec,
        total_duration_sec=total_duration_sec,
    )
