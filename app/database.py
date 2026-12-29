"""Capa de persistencia SQLite3 (WAL, FK) y repositorios base para BarCast."""

from __future__ import annotations

import os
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


def _row_to_media(row: sqlite3.Row) -> MediaFile:
    return MediaFile(
        id=int(row["id"]),
        title=str(row["title"]),
        filepath=str(row["filepath"]),
        stage=str(row["stage"]),
        media_type=str(row["media_type"]),
        file_size=int(row["file_size"]),
        file_mtime=float(row["file_mtime"]),
        duration_sec=float(row["duration_sec"]) if row["duration_sec"] is not None else None,
        width=int(row["width"]) if row["width"] is not None else None,
        height=int(row["height"]) if row["height"] is not None else None,
        video_codec=str(row["video_codec"]) if row["video_codec"] is not None else None,
        pix_fmt=str(row["pix_fmt"]) if row["pix_fmt"] is not None else None,
        audio_codec=str(row["audio_codec"]) if row["audio_codec"] is not None else None,
        faststart=bool(row["faststart"]),
        thumbnail_path=str(row["thumbnail_path"]) if row["thumbnail_path"] is not None else None,
        format_status=str(row["format_status"]),
        ad_priority=int(row["ad_priority"]),
        active=bool(row["active"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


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
