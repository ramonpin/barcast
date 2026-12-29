"""Capa de persistencia SQLite3 (WAL, FK) y repositorios base para BarCast."""

from __future__ import annotations

import os
import random
import sqlite3
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_SETTINGS: dict[str, str] = {
    # Red y Chromecast
    "chromecast_name": "",
    "chromecast_ip": "",
    "server_advertise_host": "",
    "server_port": "8000",
    # Carpetas de Vídeos
    "videos_raw_folder": "./media/videos/raw",
    "videos_cast_folder": "./media/videos/cast",
    "videos_backup_folder": "./media/videos/backup",
    # Carpetas de Anuncios
    "ads_raw_folder": "./media/anuncios/raw",
    "ads_cast_folder": "./media/anuncios/cast",
    "ads_backup_folder": "./media/anuncios/backup",
    # Miniaturas
    "thumbnails_folder": "./media/.thumbs",
    # Post-procesado
    "raw_post_action": "move_to_backup",
    # Motor de anuncios
    "ads_enabled": "1",
    "ads_mode": "every_n",
    "ads_every_n": "3",
    "ads_count_per_break": "1",
    "ads_interval_min": "15",
    "ads_probability": "25",
    "ads_cooldown_min": "0",
    "ads_cooldown_videos": "0",
    "ads_shuffle_bag": "1",
    "ads_schedule_enabled": "0",
    "ads_schedule_start": "18:00",
    "ads_schedule_end": "02:30",
    "ads_skip_short_videos_enabled": "1",
    "ads_short_video_max_sec": "120",
    "ads_volume_adjust_enabled": "1",
    "ads_volume_delta_pct": "-12",
    # Conversor FFmpeg
    "converter_max_height": "1080",
    "converter_crf": "23",
    "converter_audio_bitrate": "192k",
    "converter_threads": "0",
    "converter_auto_process": "0",
    "ads_image_duration_sec": "10",
    # Interfaz
    "default_ui_mode": "4_3_touch",
    "osk_auto_open": "1",
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS media_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    filepath TEXT UNIQUE NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('raw', 'cast')),
    media_type TEXT NOT NULL CHECK (media_type IN ('video', 'ad')),
    file_size INTEGER NOT NULL DEFAULT 0,
    file_mtime REAL NOT NULL DEFAULT 0,
    duration_sec REAL,
    width INTEGER,
    height INTEGER,
    video_codec TEXT,
    pix_fmt TEXT,
    audio_codec TEXT,
    faststart INTEGER NOT NULL DEFAULT 0,
    thumbnail_path TEXT,
    format_status TEXT NOT NULL CHECK (
        format_status IN (
            'ready',
            'ready_to_move',
            'needs_remux',
            'needs_conversion',
            'converting',
            'error'
        )
    ),
    ad_priority INTEGER NOT NULL DEFAULT 2 CHECK (ad_priority IN (1, 2, 3)),
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_media_stage_type
    ON media_files (stage, media_type);

CREATE INDEX IF NOT EXISTS idx_media_stage_type_title
    ON media_files (stage, media_type, title COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    shuffle INTEGER NOT NULL DEFAULT 0,
    loop INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS playlist_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id INTEGER NOT NULL,
    media_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE,
    FOREIGN KEY (media_id) REFERENCES media_files(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS playback_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('playlist', 'manual', 'ad_manual')),
    added_at TEXT NOT NULL,
    FOREIGN KEY (media_id) REFERENCES media_files(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS player_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    active_playlist_id INTEGER,
    current_queue_item_id INTEGER,
    current_media_id INTEGER,
    current_is_ad INTEGER NOT NULL DEFAULT 0,
    base_volume REAL NOT NULL DEFAULT 0.75,
    videos_since_last_ad INTEGER NOT NULL DEFAULT 0,
    last_ad_at TEXT,
    shuffle_bag_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (active_playlist_id) REFERENCES playlists(id) ON DELETE SET NULL,
    FOREIGN KEY (current_media_id) REFERENCES media_files(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS conversion_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_id INTEGER,
    source_path TEXT NOT NULL,
    target_path TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('move', 'remux', 'convert')),
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'done', 'failed', 'cancelled')
    ),
    progress INTEGER NOT NULL DEFAULT 0 CHECK (progress >= 0 AND progress <= 100),
    speed TEXT,
    eta_sec INTEGER,
    error_msg TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY (media_id) REFERENCES media_files(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utc_now_iso() -> str:
    """Devuelve la marca temporal actual en ISO-8601 UTC."""
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(slots=True, frozen=True)
class MediaFile:
    """Representación tipada de una fila en la tabla `media_files`."""

    id: int
    title: str
    filepath: str
    stage: str
    media_type: str
    file_size: int
    file_mtime: float
    duration_sec: float | None
    width: int | None
    height: int | None
    video_codec: str | None
    pix_fmt: str | None
    audio_codec: str | None
    faststart: bool
    thumbnail_path: str | None
    format_status: str
    ad_priority: int
    active: bool
    created_at: str
    updated_at: str


@dataclass(slots=True, frozen=True)
class MediaPage:
    """Resultado paginado de `media_files` junto con letras A–Z disponibles."""

    items: list[MediaFile]
    total: int
    page: int
    page_size: int
    total_pages: int
    available_letters: tuple[str, ...]


MEDIA_SORT_SQL: dict[str, str] = {
    "title_asc": "title COLLATE NOCASE ASC, id ASC",
    "title_desc": "title COLLATE NOCASE DESC, id DESC",
    "newest": "created_at DESC, id DESC",
    "duration_desc": "COALESCE(duration_sec, -1) DESC, title COLLATE NOCASE ASC",
    "duration_asc": (
        "CASE WHEN duration_sec IS NULL THEN 1 ELSE 0 END ASC, "
        "COALESCE(duration_sec, 0) ASC, title COLLATE NOCASE ASC"
    ),
}

_AZ_ORDER: tuple[str, ...] = (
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

_ACCENT_VARIANTS: dict[str, str] = {
    "A": "AaÁáÀàÄäÂâ",
    "E": "EeÉéÈèËëÊê",
    "I": "IiÍíÌìÏïÎî",
    "O": "OoÓóÒòÖöÔô",
    "U": "UuÚúÙùÜüÛû",
    "Ñ": "Ññ",
}

_LETTER_CHARS: dict[str, tuple[str, ...]] = {
    ltr: tuple(_ACCENT_VARIANTS.get(ltr, f"{ltr}{ltr.lower()}")) for ltr in _AZ_ORDER if ltr != "#"
}
_ALL_LETTER_CHARS: tuple[str, ...] = tuple(ch for chars in _LETTER_CHARS.values() for ch in chars)
_CHAR_TO_AZ: dict[str, str] = {ch: ltr for ltr, chars in _LETTER_CHARS.items() for ch in chars}


def _letter_clause(letter: str | None) -> tuple[str, list[object]] | None:
    if not letter:
        return None
    key = letter.strip().upper()
    if key == "#":
        placeholders = ",".join("?" for _ in _ALL_LETTER_CHARS)
        return f"SUBSTR(LTRIM(title), 1, 1) NOT IN ({placeholders})", list(_ALL_LETTER_CHARS)
    chars = _LETTER_CHARS.get(key)
    if chars is None:
        return None
    placeholders = ",".join("?" for _ in chars)
    return f"SUBSTR(LTRIM(title), 1, 1) IN ({placeholders})", list(chars)


def _append_scalar_filters(
    clauses: list[str],
    params: list[object],
    *,
    stage: str | None,
    media_type: str | None,
    format_status: str | None,
    active: bool | None,
    ad_priority: int | None,
) -> None:
    pairs: tuple[tuple[str, object | None], ...] = (
        ("stage", stage),
        ("media_type", media_type),
        ("format_status", format_status),
        ("active", int(active) if active is not None else None),
        ("ad_priority", ad_priority),
    )
    for col, val in pairs:
        if val is not None:
            clauses.append(f"{col} = ?")
            params.append(val)


def _build_media_where(
    *,
    stage: str | None = None,
    media_type: str | None = None,
    format_status: str | None = None,
    active: bool | None = None,
    ad_priority: int | None = None,
    search: str | None = None,
    letter: str | None = None,
    exclude_ids: set[int] | list[int] | tuple[int, ...] | None = None,
) -> tuple[str, list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    _append_scalar_filters(
        clauses,
        params,
        stage=stage,
        media_type=media_type,
        format_status=format_status,
        active=active,
        ad_priority=ad_priority,
    )
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        clauses.append("(title LIKE ? COLLATE NOCASE OR filepath LIKE ? COLLATE NOCASE)")
        params.extend([pattern, pattern])
    if exclude_ids:
        sorted_ids = sorted(exclude_ids)
        placeholders = ",".join("?" for _ in sorted_ids)
        clauses.append(f"id NOT IN ({placeholders})")
        params.extend(sorted_ids)
    letter_spec = _letter_clause(letter)
    if letter_spec is not None:
        clauses.append(letter_spec[0])
        params.extend(letter_spec[1])
    if not clauses:
        return "", []
    return " WHERE " + " AND ".join(clauses), params


def _extract_available_letters(
    conn: sqlite3.Connection,
    where_sql: str,
    params: list[object],
) -> tuple[str, ...]:
    rows = conn.execute(
        f"SELECT DISTINCT SUBSTR(LTRIM(title), 1, 1) AS ch FROM media_files{where_sql}",
        params,
    ).fetchall()
    found: set[str] = set()
    for row in rows:
        ch = str(row["ch"] or "")
        found.add(_CHAR_TO_AZ.get(ch, "#") if ch else "#")
    return tuple(ltr for ltr in _AZ_ORDER if ltr in found)


@dataclass(slots=True, frozen=True)
class Playlist:
    """Representación tipada de una fila en `playlists`."""

    id: int
    name: str
    shuffle: bool
    loop: bool
    created_at: str
    updated_at: str


@dataclass(slots=True, frozen=True)
class PlaylistItem:
    """Ítem ordenado de una playlist junto con los datos de `media_files`."""

    id: int
    playlist_id: int
    media_id: int
    position: int
    media: MediaFile


@dataclass(slots=True, frozen=True)
class QueueItem:
    """Ítem ordenado de la cola activa `playback_queue`."""

    id: int
    media_id: int
    position: int
    source: str
    added_at: str
    media: MediaFile


@dataclass(slots=True, frozen=True)
class PlayerStateRow:
    """Estado persistido único (`id = 1`) en `player_state`."""

    active_playlist_id: int | None
    current_queue_item_id: int | None
    current_media_id: int | None
    current_is_ad: bool
    base_volume: float
    videos_since_last_ad: int
    last_ad_at: str | None
    shuffle_bag_json: str
    updated_at: str


@dataclass(slots=True, frozen=True)
class ConversionJob:
    """Representación tipada de una fila en `conversion_jobs`."""

    id: int
    media_id: int | None
    source_path: str
    target_path: str
    action: str
    status: str
    progress: int
    speed: str | None
    eta_sec: int | None
    error_msg: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None


def _row_to_conversion_job(row: sqlite3.Row) -> ConversionJob:
    return ConversionJob(
        id=int(row["id"]),
        media_id=int(row["media_id"]) if row["media_id"] is not None else None,
        source_path=str(row["source_path"]),
        target_path=str(row["target_path"]),
        action=str(row["action"]),
        status=str(row["status"]),
        progress=int(row["progress"]),
        speed=str(row["speed"]) if row["speed"] is not None else None,
        eta_sec=int(row["eta_sec"]) if row["eta_sec"] is not None else None,
        error_msg=str(row["error_msg"]) if row["error_msg"] is not None else None,
        created_at=str(row["created_at"]),
        started_at=str(row["started_at"]) if row["started_at"] is not None else None,
        finished_at=str(row["finished_at"]) if row["finished_at"] is not None else None,
    )


_UNSET: object = object()


def _row_to_media(row: sqlite3.Row, *, prefix: str = "") -> MediaFile:
    return MediaFile(
        id=int(row[f"{prefix}id"]),
        title=str(row[f"{prefix}title"]),
        filepath=str(row[f"{prefix}filepath"]),
        stage=str(row[f"{prefix}stage"]),
        media_type=str(row[f"{prefix}media_type"]),
        file_size=int(row[f"{prefix}file_size"]),
        file_mtime=float(row[f"{prefix}file_mtime"]),
        duration_sec=(
            float(row[f"{prefix}duration_sec"])
            if row[f"{prefix}duration_sec"] is not None
            else None
        ),
        width=int(row[f"{prefix}width"]) if row[f"{prefix}width"] is not None else None,
        height=int(row[f"{prefix}height"]) if row[f"{prefix}height"] is not None else None,
        video_codec=(
            str(row[f"{prefix}video_codec"]) if row[f"{prefix}video_codec"] is not None else None
        ),
        pix_fmt=str(row[f"{prefix}pix_fmt"]) if row[f"{prefix}pix_fmt"] is not None else None,
        audio_codec=(
            str(row[f"{prefix}audio_codec"]) if row[f"{prefix}audio_codec"] is not None else None
        ),
        faststart=bool(row[f"{prefix}faststart"]),
        thumbnail_path=(
            str(row[f"{prefix}thumbnail_path"])
            if row[f"{prefix}thumbnail_path"] is not None
            else None
        ),
        format_status=str(row[f"{prefix}format_status"]),
        ad_priority=int(row[f"{prefix}ad_priority"]),
        active=bool(row[f"{prefix}active"]),
        created_at=str(row[f"{prefix}created_at"]),
        updated_at=str(row[f"{prefix}updated_at"]),
    )


_MEDIA_JOIN_COLS = """
    m.id AS m_id,
    m.title AS m_title,
    m.filepath AS m_filepath,
    m.stage AS m_stage,
    m.media_type AS m_media_type,
    m.file_size AS m_file_size,
    m.file_mtime AS m_file_mtime,
    m.duration_sec AS m_duration_sec,
    m.width AS m_width,
    m.height AS m_height,
    m.video_codec AS m_video_codec,
    m.pix_fmt AS m_pix_fmt,
    m.audio_codec AS m_audio_codec,
    m.faststart AS m_faststart,
    m.thumbnail_path AS m_thumbnail_path,
    m.format_status AS m_format_status,
    m.ad_priority AS m_ad_priority,
    m.active AS m_active,
    m.created_at AS m_created_at,
    m.updated_at AS m_updated_at
"""


def _row_to_playlist(row: sqlite3.Row) -> Playlist:
    return Playlist(
        id=int(row["id"]),
        name=str(row["name"]),
        shuffle=bool(row["shuffle"]),
        loop=bool(row["loop"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_playlist_item(row: sqlite3.Row) -> PlaylistItem:
    return PlaylistItem(
        id=int(row["id"]),
        playlist_id=int(row["playlist_id"]),
        media_id=int(row["media_id"]),
        position=int(row["position"]),
        media=_row_to_media(row, prefix="m_"),
    )


def _row_to_queue_item(row: sqlite3.Row) -> QueueItem:
    return QueueItem(
        id=int(row["id"]),
        media_id=int(row["media_id"]),
        position=int(row["position"]),
        source=str(row["source"]),
        added_at=str(row["added_at"]),
        media=_row_to_media(row, prefix="m_"),
    )


def _row_to_player_state(row: sqlite3.Row) -> PlayerStateRow:
    return PlayerStateRow(
        active_playlist_id=(
            int(row["active_playlist_id"]) if row["active_playlist_id"] is not None else None
        ),
        current_queue_item_id=(
            int(row["current_queue_item_id"]) if row["current_queue_item_id"] is not None else None
        ),
        current_media_id=(
            int(row["current_media_id"]) if row["current_media_id"] is not None else None
        ),
        current_is_ad=bool(row["current_is_ad"]),
        base_volume=float(row["base_volume"]),
        videos_since_last_ad=int(row["videos_since_last_ad"]),
        last_ad_at=str(row["last_ad_at"]) if row["last_ad_at"] is not None else None,
        shuffle_bag_json=str(row["shuffle_bag_json"] or "[]"),
        updated_at=str(row["updated_at"]),
    )


def _renumber_queue(conn: sqlite3.Connection) -> None:
    rows = conn.execute("SELECT id FROM playback_queue ORDER BY position ASC, id ASC").fetchall()
    conn.executemany(
        "UPDATE playback_queue SET position = ? WHERE id = ?",
        [(idx, int(r["id"])) for idx, r in enumerate(rows)],
    )


def _renumber_playlist_items(conn: sqlite3.Connection, playlist_id: int) -> None:
    rows = conn.execute(
        "SELECT id FROM playlist_items WHERE playlist_id = ? ORDER BY position ASC, id ASC",
        (playlist_id,),
    ).fetchall()
    conn.executemany(
        "UPDATE playlist_items SET position = ? WHERE id = ?",
        [(idx, int(r["id"])) for idx, r in enumerate(rows)],
    )


def _swap_positions(
    conn: sqlite3.Connection,
    table: str,
    ordered_ids: list[int],
    item_id: int,
    direction: int,
) -> bool:
    if item_id not in ordered_ids or direction == 0:
        return False
    idx = ordered_ids.index(item_id)
    target = idx + (-1 if direction < 0 else 1)
    if not (0 <= target < len(ordered_ids)):
        return False
    ordered_ids[idx], ordered_ids[target] = ordered_ids[target], ordered_ids[idx]
    conn.executemany(
        f"UPDATE {table} SET position = ? WHERE id = ?",
        [(pos, row_id) for pos, row_id in enumerate(ordered_ids)],
    )
    return True


class Database:
    """Acceso centralizado a SQLite3 con WAL, FK y busy_timeout activos."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        raw_path = db_path if db_path is not None else os.environ.get("BARCAST_DB_PATH")
        self.path = Path(raw_path) if raw_path else Path("barcast.db")

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Abre una conexión SQLite configurada con WAL, FK y busy_timeout."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        """Crea el esquema de forma idempotente y siembra valores por defecto."""
        now = utc_now_iso()
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.executemany(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                list(DEFAULT_SETTINGS.items()),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO player_state (id, updated_at)
                VALUES (1, ?)
                """,
                (now,),
            )

    # ------------------------------------------------------------------
    # Settings
    # ------------------------------------------------------------------

    def get_settings(self) -> dict[str, str]:
        """Devuelve todas las claves de configuración con fallback a defaults."""
        merged = dict(DEFAULT_SETTINGS)
        with self.connection() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        for row in rows:
            merged[str(row["key"])] = str(row["value"])
        return merged

    def get_setting(self, key: str, default: str = "") -> str:
        """Lee un valor puntual de `settings`."""
        with self.connection() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is not None:
            return str(row["value"])
        return DEFAULT_SETTINGS.get(key, default)

    def set_setting(self, key: str, value: str) -> None:
        """Inserta o actualiza una clave en `settings`."""
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def set_settings(self, updates: Mapping[str, str]) -> None:
        """Inserta o actualiza múltiples claves en una sola transacción."""
        with self.connection() as conn:
            conn.executemany(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                list(updates.items()),
            )

    # ------------------------------------------------------------------
    # Media files
    # ------------------------------------------------------------------

    def list_media(
        self,
        *,
        stage: str | None = None,
        media_type: str | None = None,
        format_status: str | None = None,
        search: str | None = None,
    ) -> list[MediaFile]:
        """Lista registros de `media_files` aplicando filtros opcionales."""
        clauses: list[str] = []
        params: list[object] = []

        if stage is not None:
            clauses.append("stage = ?")
            params.append(stage)
        if media_type is not None:
            clauses.append("media_type = ?")
            params.append(media_type)
        if format_status is not None:
            clauses.append("format_status = ?")
            params.append(format_status)
        if search:
            pattern = f"%{search.strip()}%"
            clauses.append("(title LIKE ? COLLATE NOCASE OR filepath LIKE ? COLLATE NOCASE)")
            params.extend([pattern, pattern])

        sql = "SELECT * FROM media_files"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY stage ASC, media_type DESC, title COLLATE NOCASE ASC"

        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_media(row) for row in rows]

    def list_media_page(
        self,
        *,
        stage: str | None = None,
        media_type: str | None = None,
        format_status: str | None = None,
        active: bool | None = None,
        ad_priority: int | None = None,
        search: str | None = None,
        letter: str | None = None,
        exclude_ids: set[int] | list[int] | tuple[int, ...] | None = None,
        sort: str = "title_asc",
        page: int = 1,
        page_size: int = 25,
    ) -> MediaPage:
        """Devuelve una página de `media_files` junto con letras A–Z disponibles."""
        safe_page_size = max(1, page_size)
        order_sql = MEDIA_SORT_SQL.get(sort, MEDIA_SORT_SQL["title_asc"])
        base_where, base_params = _build_media_where(
            stage=stage,
            media_type=media_type,
            format_status=format_status,
            active=active,
            ad_priority=ad_priority,
            search=search,
            letter=None,
            exclude_ids=exclude_ids,
        )
        where_sql, params = _build_media_where(
            stage=stage,
            media_type=media_type,
            format_status=format_status,
            active=active,
            ad_priority=ad_priority,
            search=search,
            letter=letter,
            exclude_ids=exclude_ids,
        )
        with self.connection() as conn:
            available_letters = _extract_available_letters(conn, base_where, base_params)
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM media_files{where_sql}",
                params,
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            total_pages = max(1, (total + safe_page_size - 1) // safe_page_size)
            safe_page = max(1, min(page, total_pages))
            offset = (safe_page - 1) * safe_page_size
            rows = conn.execute(
                f"SELECT * FROM media_files{where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
                [*params, safe_page_size, offset],
            ).fetchall()
        return MediaPage(
            items=[_row_to_media(row) for row in rows],
            total=total,
            page=safe_page,
            page_size=safe_page_size,
            total_pages=total_pages,
            available_letters=available_letters,
        )

    def list_media_ids(
        self,
        *,
        stage: str | None = None,
        media_type: str | None = None,
        format_status: str | None = None,
        active: bool | None = None,
        ad_priority: int | None = None,
        search: str | None = None,
        letter: str | None = None,
        exclude_ids: set[int] | list[int] | tuple[int, ...] | None = None,
        sort: str = "title_asc",
    ) -> list[int]:
        """Devuelve los IDs de `media_files` que cumplen el filtro y orden indicados."""
        order_sql = MEDIA_SORT_SQL.get(sort, MEDIA_SORT_SQL["title_asc"])
        where_sql, params = _build_media_where(
            stage=stage,
            media_type=media_type,
            format_status=format_status,
            active=active,
            ad_priority=ad_priority,
            search=search,
            letter=letter,
            exclude_ids=exclude_ids,
        )
        with self.connection() as conn:
            rows = conn.execute(
                f"SELECT id FROM media_files{where_sql} ORDER BY {order_sql}",
                params,
            ).fetchall()
        return [int(row["id"]) for row in rows]

    def get_media_by_id(self, media_id: int) -> MediaFile | None:
        """Obtiene un medio por su identificador."""
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM media_files WHERE id = ?", (media_id,)).fetchone()
        return _row_to_media(row) if row is not None else None

    def get_media_by_filepath(self, filepath: str) -> MediaFile | None:
        """Obtiene un medio por su ruta canónica en disco."""
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM media_files WHERE filepath = ?",
                (filepath,),
            ).fetchone()
        return _row_to_media(row) if row is not None else None

    def upsert_media(
        self,
        *,
        title: str,
        filepath: str,
        stage: str,
        media_type: str,
        file_size: int,
        file_mtime: float,
        duration_sec: float | None,
        width: int | None,
        height: int | None,
        video_codec: str | None,
        pix_fmt: str | None,
        audio_codec: str | None,
        faststart: bool,
        format_status: str,
        thumbnail_path: str | None = None,
        ad_priority: int = 2,
        active: bool = True,
    ) -> MediaFile:
        """Inserta o actualiza por `filepath` preservando `id`, `ad_priority` y `active`."""
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO media_files (
                    title, filepath, stage, media_type, file_size, file_mtime,
                    duration_sec, width, height, video_codec, pix_fmt, audio_codec,
                    faststart, thumbnail_path, format_status, ad_priority, active,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(filepath) DO UPDATE SET
                    title = excluded.title,
                    stage = excluded.stage,
                    media_type = excluded.media_type,
                    file_size = excluded.file_size,
                    file_mtime = excluded.file_mtime,
                    duration_sec = excluded.duration_sec,
                    width = excluded.width,
                    height = excluded.height,
                    video_codec = excluded.video_codec,
                    pix_fmt = excluded.pix_fmt,
                    audio_codec = excluded.audio_codec,
                    faststart = excluded.faststart,
                    format_status = excluded.format_status,
                    thumbnail_path = COALESCE(
                        excluded.thumbnail_path, media_files.thumbnail_path
                    ),
                    updated_at = excluded.updated_at
                """,
                (
                    title,
                    filepath,
                    stage,
                    media_type,
                    file_size,
                    file_mtime,
                    duration_sec,
                    width,
                    height,
                    video_codec,
                    pix_fmt,
                    audio_codec,
                    int(faststart),
                    thumbnail_path,
                    format_status,
                    ad_priority,
                    int(active),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM media_files WHERE filepath = ?",
                (filepath,),
            ).fetchone()
        assert row is not None
        return _row_to_media(row)

    def update_media_thumbnail(self, media_id: int, thumbnail_path: str | None) -> None:
        """Actualiza la ruta relativa de miniatura de un medio."""
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE media_files
                SET thumbnail_path = ?, updated_at = ?
                WHERE id = ?
                """,
                (thumbnail_path, utc_now_iso(), media_id),
            )

    def update_media_duration(self, media_id: int, duration_sec: float) -> MediaFile | None:
        """Actualiza la duración objetivo/registrada de un medio."""
        if duration_sec <= 0:
            raise ValueError("duration_sec debe ser mayor que 0")
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE media_files
                SET duration_sec = ?, updated_at = ?
                WHERE id = ?
                """,
                (float(duration_sec), utc_now_iso(), media_id),
            )
            row = conn.execute("SELECT * FROM media_files WHERE id = ?", (media_id,)).fetchone()
        return _row_to_media(row) if row is not None else None

    def delete_media_missing_paths(
        self,
        stage: str,
        media_type: str,
        existing_paths: set[str],
    ) -> int:
        """Elimina registros de una raíz `(stage, media_type)` que ya no están en disco."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id, filepath FROM media_files WHERE stage = ? AND media_type = ?",
                (stage, media_type),
            ).fetchall()
            to_delete = [int(r["id"]) for r in rows if str(r["filepath"]) not in existing_paths]
            if to_delete:
                placeholders = ",".join("?" for _ in to_delete)
                conn.execute(
                    f"DELETE FROM media_files WHERE id IN ({placeholders})",
                    to_delete,
                )
        return len(to_delete)

    def get_media_counts(self) -> dict[str, int]:
        """Devuelve contadores agregados de vídeos y anuncios en `cast/` y `raw/`."""
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT stage, media_type, active, COUNT(*) AS cnt
                FROM media_files
                GROUP BY stage, media_type, active
                """
            ).fetchall()

        counts = {
            "videos_cast": 0,
            "ads_cast": 0,
            "ads_cast_active": 0,
            "raw_videos": 0,
            "raw_ads": 0,
            "raw_total": 0,
            "total_cast": 0,
        }
        for row in rows:
            stage = str(row["stage"])
            mtype = str(row["media_type"])
            active = bool(row["active"])
            cnt = int(row["cnt"])
            if stage == "cast" and mtype == "video":
                counts["videos_cast"] += cnt
            elif stage == "cast" and mtype == "ad":
                counts["ads_cast"] += cnt
                if active:
                    counts["ads_cast_active"] += cnt
            elif stage == "raw" and mtype == "video":
                counts["raw_videos"] += cnt
            elif stage == "raw" and mtype == "ad":
                counts["raw_ads"] += cnt

        counts["raw_total"] = counts["raw_videos"] + counts["raw_ads"]
        counts["total_cast"] = counts["videos_cast"] + counts["ads_cast"]
        return counts

    def list_active_cast_ads(self) -> list[MediaFile]:
        """Devuelve los anuncios en `stage='cast'` que están activos."""
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM media_files
                WHERE stage = 'cast' AND media_type = 'ad' AND active = 1
                ORDER BY ad_priority DESC, title COLLATE NOCASE ASC
                """
            ).fetchall()
        return [_row_to_media(row) for row in rows]

    def update_media_ad_options(
        self,
        media_id: int,
        *,
        active: bool | None = None,
        ad_priority: int | None = None,
    ) -> MediaFile | None:
        """Actualiza `active` y/o `ad_priority` de un anuncio."""
        updates: list[str] = []
        params: list[object] = []
        if active is not None:
            updates.append("active = ?")
            params.append(int(active))
        if ad_priority is not None:
            if ad_priority not in (1, 2, 3):
                raise ValueError("ad_priority debe ser 1, 2 o 3")
            updates.append("ad_priority = ?")
            params.append(ad_priority)
        if not updates:
            return self.get_media_by_id(media_id)

        updates.append("updated_at = ?")
        params.append(utc_now_iso())
        params.append(media_id)

        with self.connection() as conn:
            conn.execute(
                f"UPDATE media_files SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            row = conn.execute("SELECT * FROM media_files WHERE id = ?", (media_id,)).fetchone()
        return _row_to_media(row) if row is not None else None

    def set_all_cast_ads_active(self, active: bool) -> int:
        """Activa o desactiva todos los anuncios en `stage = 'cast' AND media_type = 'ad'`."""
        with self.connection() as conn:
            cur = conn.execute(
                """
                UPDATE media_files
                SET active = ?, updated_at = ?
                WHERE stage = 'cast' AND media_type = 'ad'
                """,
                (int(active), utc_now_iso()),
            )
        return cur.rowcount

    # ------------------------------------------------------------------
    # Playlists y playlist_items
    # ------------------------------------------------------------------

    def list_playlists(self) -> list[Playlist]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM playlists ORDER BY name COLLATE NOCASE ASC"
            ).fetchall()
        return [_row_to_playlist(row) for row in rows]

    def get_playlist(self, playlist_id: int) -> Playlist | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
        return _row_to_playlist(row) if row is not None else None

    def create_playlist(
        self,
        name: str,
        *,
        shuffle: bool = False,
        loop: bool = False,
    ) -> Playlist:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("El nombre de la playlist no puede estar vacío")
        now = utc_now_iso()
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO playlists (name, shuffle, loop, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (clean_name, int(shuffle), int(loop), now, now),
            )
            row = conn.execute(
                "SELECT * FROM playlists WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
        assert row is not None
        return _row_to_playlist(row)

    def update_playlist(
        self,
        playlist_id: int,
        *,
        name: str | None = None,
        shuffle: bool | None = None,
        loop: bool | None = None,
    ) -> Playlist | None:
        updates: list[str] = []
        params: list[object] = []
        if name is not None:
            clean = name.strip()
            if not clean:
                raise ValueError("El nombre de la playlist no puede estar vacío")
            updates.append("name = ?")
            params.append(clean)
        if shuffle is not None:
            updates.append("shuffle = ?")
            params.append(int(shuffle))
        if loop is not None:
            updates.append("loop = ?")
            params.append(int(loop))
        if not updates:
            return self.get_playlist(playlist_id)

        updates.append("updated_at = ?")
        params.append(utc_now_iso())
        params.append(playlist_id)

        with self.connection() as conn:
            conn.execute(
                f"UPDATE playlists SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            row = conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
        return _row_to_playlist(row) if row is not None else None

    def delete_playlist(self, playlist_id: int) -> bool:
        with self.connection() as conn:
            cur = conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
        return cur.rowcount > 0

    def get_playlist_items(self, playlist_id: int) -> list[PlaylistItem]:
        with self.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT pi.id, pi.playlist_id, pi.media_id, pi.position, {_MEDIA_JOIN_COLS}
                FROM playlist_items pi
                JOIN media_files m ON m.id = pi.media_id
                WHERE pi.playlist_id = ?
                ORDER BY pi.position ASC, pi.id ASC
                """,
                (playlist_id,),
            ).fetchall()
        return [_row_to_playlist_item(row) for row in rows]

    def get_playlist_stats(self) -> dict[int, tuple[int, float]]:
        """Devuelve `{playlist_id: (cantidad_items, duracion_total_seg)}`."""
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT pi.playlist_id,
                       COUNT(*) AS cnt,
                       COALESCE(SUM(COALESCE(m.duration_sec, 0.0)), 0.0) AS total_dur
                FROM playlist_items pi
                JOIN media_files m ON m.id = pi.media_id
                GROUP BY pi.playlist_id
                """
            ).fetchall()
        return {int(r["playlist_id"]): (int(r["cnt"]), float(r["total_dur"])) for r in rows}

    def add_playlist_item(self, playlist_id: int, media_id: int) -> PlaylistItem:
        with self.connection() as conn:
            pos_row = conn.execute(
                "SELECT COALESCE(MAX(position) + 1, 0) FROM playlist_items WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchone()
            next_pos = int(pos_row[0]) if pos_row else 0
            cur = conn.execute(
                "INSERT INTO playlist_items (playlist_id, media_id, position) VALUES (?, ?, ?)",
                (playlist_id, media_id, next_pos),
            )
            conn.execute(
                "UPDATE playlists SET updated_at = ? WHERE id = ?",
                (utc_now_iso(), playlist_id),
            )
            row = conn.execute(
                f"""
                SELECT pi.id, pi.playlist_id, pi.media_id, pi.position, {_MEDIA_JOIN_COLS}
                FROM playlist_items pi
                JOIN media_files m ON m.id = pi.media_id
                WHERE pi.id = ?
                """,
                (cur.lastrowid,),
            ).fetchone()
        assert row is not None
        return _row_to_playlist_item(row)

    def remove_playlist_item(self, playlist_id: int, item_id: int) -> bool:
        with self.connection() as conn:
            cur = conn.execute(
                "DELETE FROM playlist_items WHERE playlist_id = ? AND id = ?",
                (playlist_id, item_id),
            )
            if cur.rowcount > 0:
                _renumber_playlist_items(conn, playlist_id)
                conn.execute(
                    "UPDATE playlists SET updated_at = ? WHERE id = ?",
                    (utc_now_iso(), playlist_id),
                )
                return True
        return False

    def move_playlist_item(self, playlist_id: int, item_id: int, direction: int) -> bool:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM playlist_items WHERE playlist_id = ? ORDER BY position ASC, id ASC",
                (playlist_id,),
            ).fetchall()
            ordered = [int(r["id"]) for r in rows]
            moved = _swap_positions(conn, "playlist_items", ordered, item_id, direction)
            if moved:
                conn.execute(
                    "UPDATE playlists SET updated_at = ? WHERE id = ?",
                    (utc_now_iso(), playlist_id),
                )
            return moved

    def get_playlist_media_ids(self, playlist_id: int) -> set[int]:
        """Devuelve el conjunto de `media_id` ya incluidos en la playlist."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT media_id FROM playlist_items WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchall()
        return {int(row["media_id"]) for row in rows}

    def add_playlist_items_bulk(
        self,
        playlist_id: int,
        media_ids: list[int],
        *,
        skip_duplicates: bool = True,
    ) -> int:
        """Inserta múltiples vídeos en una playlist dentro de una sola transacción."""
        if not media_ids:
            return 0
        with self.connection() as conn:
            seen: set[int] = set()
            if skip_duplicates:
                existing = conn.execute(
                    "SELECT media_id FROM playlist_items WHERE playlist_id = ?",
                    (playlist_id,),
                ).fetchall()
                seen = {int(row["media_id"]) for row in existing}
            to_insert: list[int] = []
            for mid in media_ids:
                if skip_duplicates and mid in seen:
                    continue
                seen.add(mid)
                to_insert.append(mid)
            if not to_insert:
                return 0
            pos_row = conn.execute(
                "SELECT COALESCE(MAX(position) + 1, 0) FROM playlist_items WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchone()
            start_pos = int(pos_row[0]) if pos_row else 0
            conn.executemany(
                "INSERT INTO playlist_items (playlist_id, media_id, position) VALUES (?, ?, ?)",
                [(playlist_id, mid, start_pos + idx) for idx, mid in enumerate(to_insert)],
            )
            conn.execute(
                "UPDATE playlists SET updated_at = ? WHERE id = ?",
                (utc_now_iso(), playlist_id),
            )
        return len(to_insert)

    def clear_playlist_items(self, playlist_id: int) -> int:
        """Vacía todos los ítems de una playlist."""
        with self.connection() as conn:
            cur = conn.execute(
                "DELETE FROM playlist_items WHERE playlist_id = ?",
                (playlist_id,),
            )
            if cur.rowcount > 0:
                conn.execute(
                    "UPDATE playlists SET updated_at = ? WHERE id = ?",
                    (utc_now_iso(), playlist_id),
                )
        return cur.rowcount

    def move_playlist_item_to_top(self, playlist_id: int, item_id: int) -> bool:
        """Mueve un ítem de la playlist a la posición 0."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM playlist_items WHERE playlist_id = ? ORDER BY position ASC, id ASC",
                (playlist_id,),
            ).fetchall()
            ordered = [int(r["id"]) for r in rows]
            if item_id not in ordered or ordered[0] == item_id:
                return False
            ordered.remove(item_id)
            ordered.insert(0, item_id)
            conn.executemany(
                "UPDATE playlist_items SET position = ? WHERE id = ?",
                [(pos, row_id) for pos, row_id in enumerate(ordered)],
            )
            conn.execute(
                "UPDATE playlists SET updated_at = ? WHERE id = ?",
                (utc_now_iso(), playlist_id),
            )
        return True

    # ------------------------------------------------------------------
    # Cola activa (`playback_queue`)
    # ------------------------------------------------------------------

    def list_queue(self) -> list[QueueItem]:
        with self.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT q.id, q.media_id, q.position, q.source, q.added_at, {_MEDIA_JOIN_COLS}
                FROM playback_queue q
                JOIN media_files m ON m.id = q.media_id
                ORDER BY q.position ASC, q.id ASC
                """
            ).fetchall()
        return [_row_to_queue_item(row) for row in rows]

    def get_queue_item(self, item_id: int) -> QueueItem | None:
        with self.connection() as conn:
            row = conn.execute(
                f"""
                SELECT q.id, q.media_id, q.position, q.source, q.added_at, {_MEDIA_JOIN_COLS}
                FROM playback_queue q
                JOIN media_files m ON m.id = q.media_id
                WHERE q.id = ?
                """,
                (item_id,),
            ).fetchone()
        return _row_to_queue_item(row) if row is not None else None

    def enqueue_media(self, media_id: int, *, source: str = "manual") -> QueueItem:
        now = utc_now_iso()
        with self.connection() as conn:
            pos_row = conn.execute(
                "SELECT COALESCE(MAX(position) + 1, 0) FROM playback_queue"
            ).fetchone()
            next_pos = int(pos_row[0]) if pos_row else 0
            cur = conn.execute(
                """
                INSERT INTO playback_queue (media_id, position, source, added_at)
                VALUES (?, ?, ?, ?)
                """,
                (media_id, next_pos, source, now),
            )
            row = conn.execute(
                f"""
                SELECT q.id, q.media_id, q.position, q.source, q.added_at, {_MEDIA_JOIN_COLS}
                FROM playback_queue q
                JOIN media_files m ON m.id = q.media_id
                WHERE q.id = ?
                """,
                (cur.lastrowid,),
            ).fetchone()
        assert row is not None
        return _row_to_queue_item(row)

    def insert_queue_after(
        self,
        after_item_id: int | None,
        media_id: int,
        *,
        source: str = "ad_manual",
    ) -> QueueItem:
        now = utc_now_iso()
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM playback_queue ORDER BY position ASC, id ASC"
            ).fetchall()
            ordered = [int(r["id"]) for r in rows]
            insert_idx = 0
            if after_item_id is not None and after_item_id in ordered:
                insert_idx = ordered.index(after_item_id) + 1

            cur = conn.execute(
                """
                INSERT INTO playback_queue (media_id, position, source, added_at)
                VALUES (?, ?, ?, ?)
                """,
                (media_id, insert_idx, source, now),
            )
            new_id = int(cur.lastrowid or 0)
            ordered.insert(insert_idx, new_id)
            conn.executemany(
                "UPDATE playback_queue SET position = ? WHERE id = ?",
                [(pos, row_id) for pos, row_id in enumerate(ordered)],
            )
            row = conn.execute(
                f"""
                SELECT q.id, q.media_id, q.position, q.source, q.added_at, {_MEDIA_JOIN_COLS}
                FROM playback_queue q
                JOIN media_files m ON m.id = q.media_id
                WHERE q.id = ?
                """,
                (new_id,),
            ).fetchone()
        assert row is not None
        return _row_to_queue_item(row)

    def replace_queue_from_media_ids(
        self,
        media_ids: list[int],
        *,
        source: str = "playlist",
    ) -> list[QueueItem]:
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute("DELETE FROM playback_queue")
            conn.executemany(
                """
                INSERT INTO playback_queue (media_id, position, source, added_at)
                VALUES (?, ?, ?, ?)
                """,
                [(mid, idx, source, now) for idx, mid in enumerate(media_ids)],
            )
        return self.list_queue()

    def remove_queue_item(self, item_id: int) -> bool:
        with self.connection() as conn:
            cur = conn.execute("DELETE FROM playback_queue WHERE id = ?", (item_id,))
            if cur.rowcount > 0:
                _renumber_queue(conn)
                return True
        return False

    def move_queue_item(self, item_id: int, direction: int) -> bool:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM playback_queue ORDER BY position ASC, id ASC"
            ).fetchall()
            ordered = [int(r["id"]) for r in rows]
            return _swap_positions(conn, "playback_queue", ordered, item_id, direction)

    def move_queue_item_after(self, item_id: int, after_item_id: int | None) -> bool:
        """Mueve un ítem existente justo después de `after_item_id` (o a posición 0)."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM playback_queue ORDER BY position ASC, id ASC"
            ).fetchall()
            ordered = [int(r["id"]) for r in rows]
            if item_id not in ordered or item_id == after_item_id:
                return False
            new_order = [row_id for row_id in ordered if row_id != item_id]
            if after_item_id is not None and after_item_id in new_order:
                insert_idx = new_order.index(after_item_id) + 1
            else:
                insert_idx = 0
            new_order.insert(insert_idx, item_id)
            if new_order == ordered:
                return False
            conn.executemany(
                "UPDATE playback_queue SET position = ? WHERE id = ?",
                [(pos, row_id) for pos, row_id in enumerate(new_order)],
            )
        return True

    def clear_queue(self, *, keep_item_id: int | None = None) -> int:
        with self.connection() as conn:
            if keep_item_id is None:
                cur = conn.execute("DELETE FROM playback_queue")
                return cur.rowcount
            cur = conn.execute(
                "DELETE FROM playback_queue WHERE id != ?",
                (keep_item_id,),
            )
            _renumber_queue(conn)
            return cur.rowcount

    def shuffle_queue_after(
        self,
        current_item_id: int | None,
        rng: random.Random | None = None,
    ) -> list[QueueItem]:
        generator = rng or random.Random()
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT id FROM playback_queue ORDER BY position ASC, id ASC"
            ).fetchall()
            ordered = [int(r["id"]) for r in rows]
            if current_item_id is not None and current_item_id in ordered:
                split = ordered.index(current_item_id) + 1
                prefix = ordered[:split]
                suffix = ordered[split:]
                generator.shuffle(suffix)
                new_order = prefix + suffix
            else:
                new_order = list(ordered)
                generator.shuffle(new_order)
            conn.executemany(
                "UPDATE playback_queue SET position = ? WHERE id = ?",
                [(pos, row_id) for pos, row_id in enumerate(new_order)],
            )
        return self.list_queue()

    # ------------------------------------------------------------------
    # Estado persistido del reproductor (`player_state`)
    # ------------------------------------------------------------------

    def get_player_state(self) -> PlayerStateRow:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM player_state WHERE id = 1").fetchone()
        assert row is not None
        return _row_to_player_state(row)

    def update_player_state(
        self,
        *,
        active_playlist_id: int | None | object = _UNSET,
        current_queue_item_id: int | None | object = _UNSET,
        current_media_id: int | None | object = _UNSET,
        current_is_ad: bool | object = _UNSET,
        base_volume: float | object = _UNSET,
        videos_since_last_ad: int | object = _UNSET,
        last_ad_at: str | None | object = _UNSET,
        shuffle_bag_json: str | object = _UNSET,
    ) -> PlayerStateRow:
        fields: list[tuple[str, object]] = [
            ("active_playlist_id", active_playlist_id),
            ("current_queue_item_id", current_queue_item_id),
            ("current_media_id", current_media_id),
            (
                "current_is_ad",
                int(bool(current_is_ad)) if current_is_ad is not _UNSET else _UNSET,
            ),
            ("base_volume", base_volume),
            ("videos_since_last_ad", videos_since_last_ad),
            ("last_ad_at", last_ad_at),
            ("shuffle_bag_json", shuffle_bag_json),
        ]
        updates: list[str] = []
        params: list[object] = []
        for col, val in fields:
            if val is not _UNSET:
                updates.append(f"{col} = ?")
                params.append(val)
        updates.append("updated_at = ?")
        params.append(utc_now_iso())

        with self.connection() as conn:
            conn.execute(
                f"UPDATE player_state SET {', '.join(updates)} WHERE id = 1",
                params,
            )
            row = conn.execute("SELECT * FROM player_state WHERE id = 1").fetchone()
        assert row is not None
        return _row_to_player_state(row)

    # ------------------------------------------------------------------
    # Crash recovery de trabajos de conversión
    # ------------------------------------------------------------------

    def recover_running_conversion_jobs(
        self,
        reason: str = "Interrumpido por reinicio del servidor",
    ) -> int:
        """Marca como `failed` los jobs en `running` y restablece `format_status`."""
        now = utc_now_iso()
        with self.connection() as conn:
            cur = conn.execute(
                """
                UPDATE conversion_jobs
                SET status = 'failed', error_msg = ?, finished_at = ?
                WHERE status = 'running'
                """,
                (reason, now),
            )
            conn.execute(
                """
                UPDATE media_files
                SET format_status = CASE
                        WHEN stage = 'cast' THEN 'ready'
                        ELSE 'needs_conversion'
                    END,
                    updated_at = ?
                WHERE format_status = 'converting'
                """,
                (now,),
            )
        return cur.rowcount

    # ------------------------------------------------------------------
    # Trabajos de conversión (`conversion_jobs`) y promoción raw -> cast
    # ------------------------------------------------------------------

    def update_media_format_status(self, media_id: int, format_status: str) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE media_files SET format_status = ?, updated_at = ? WHERE id = ?",
                (format_status, utc_now_iso(), media_id),
            )

    def promote_media_to_cast(
        self,
        media_id: int,
        *,
        new_filepath: str,
        file_size: int,
        file_mtime: float,
        duration_sec: float | None,
        width: int | None,
        height: int | None,
        video_codec: str | None,
        pix_fmt: str | None,
        audio_codec: str | None,
        faststart: bool,
        thumbnail_path: str | None,
    ) -> MediaFile:
        """Promociona en sitio (`UPDATE`) un archivo `raw` → `cast` preservando su `id`."""
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE media_files
                SET filepath = ?,
                    stage = 'cast',
                    file_size = ?,
                    file_mtime = ?,
                    duration_sec = ?,
                    width = ?,
                    height = ?,
                    video_codec = ?,
                    pix_fmt = ?,
                    audio_codec = ?,
                    faststart = ?,
                    thumbnail_path = COALESCE(?, thumbnail_path),
                    format_status = 'ready',
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    new_filepath,
                    file_size,
                    file_mtime,
                    duration_sec,
                    width,
                    height,
                    video_codec,
                    pix_fmt,
                    audio_codec,
                    int(faststart),
                    thumbnail_path,
                    now,
                    media_id,
                ),
            )
            row = conn.execute("SELECT * FROM media_files WHERE id = ?", (media_id,)).fetchone()
        assert row is not None
        return _row_to_media(row)

    def create_conversion_job(
        self,
        media_id: int,
        source_path: str,
        target_path: str,
        action: str,
    ) -> ConversionJob:
        now = utc_now_iso()
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO conversion_jobs (
                    media_id, source_path, target_path, action, status, progress, created_at
                ) VALUES (?, ?, ?, ?, 'queued', 0, ?)
                """,
                (media_id, source_path, target_path, action, now),
            )
            row = conn.execute(
                "SELECT * FROM conversion_jobs WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
        assert row is not None
        return _row_to_conversion_job(row)

    def get_conversion_job(self, job_id: int) -> ConversionJob | None:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM conversion_jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_conversion_job(row) if row is not None else None

    def get_next_queued_job(self) -> ConversionJob | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM conversion_jobs
                WHERE status = 'queued'
                ORDER BY id ASC
                LIMIT 1
                """
            ).fetchone()
        return _row_to_conversion_job(row) if row is not None else None

    def get_active_conversion_job(self) -> ConversionJob | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT * FROM conversion_jobs
                WHERE status = 'running'
                ORDER BY id ASC
                LIMIT 1
                """
            ).fetchone()
        return _row_to_conversion_job(row) if row is not None else None

    def list_conversion_jobs(self, *, limit: int = 20) -> list[ConversionJob]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM conversion_jobs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_conversion_job(row) for row in rows]

    def has_pending_job_for_media(self, media_id: int) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM conversion_jobs
                WHERE media_id = ? AND status IN ('queued', 'running')
                LIMIT 1
                """,
                (media_id,),
            ).fetchone()
        return row is not None

    def update_conversion_job(
        self,
        job_id: int,
        *,
        status: str | object = _UNSET,
        progress: int | object = _UNSET,
        speed: str | None | object = _UNSET,
        eta_sec: int | None | object = _UNSET,
        error_msg: str | None | object = _UNSET,
        target_path: str | object = _UNSET,
        started_at: str | None | object = _UNSET,
        finished_at: str | None | object = _UNSET,
    ) -> ConversionJob | None:
        fields: list[tuple[str, object]] = [
            ("status", status),
            ("progress", progress),
            ("speed", speed),
            ("eta_sec", eta_sec),
            ("error_msg", error_msg),
            ("target_path", target_path),
            ("started_at", started_at),
            ("finished_at", finished_at),
        ]
        updates: list[str] = []
        params: list[object] = []
        for col, val in fields:
            if val is not _UNSET:
                updates.append(f"{col} = ?")
                params.append(val)
        if not updates:
            return self.get_conversion_job(job_id)
        params.append(job_id)

        with self.connection() as conn:
            conn.execute(
                f"UPDATE conversion_jobs SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            row = conn.execute("SELECT * FROM conversion_jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_conversion_job(row) if row is not None else None
