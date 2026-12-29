"""Tests unitarios de la capa SQLite3 (`app.database`)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.database import DEFAULT_SETTINGS, Database, utc_now_iso


def test_pragmas_and_default_seed(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.init_schema()

    with db.connection() as conn:
        journal = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        state_row = conn.execute("SELECT id, base_volume FROM player_state").fetchone()

    assert str(journal).lower() == "wal"
    assert int(fk) == 1
    assert state_row is not None
    assert int(state_row["id"]) == 1
    assert db.get_settings() == DEFAULT_SETTINGS


def test_player_state_singleton_check(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.init_schema()

    with pytest.raises(sqlite3.IntegrityError):
        with db.connection() as conn:
            conn.execute(
                "INSERT INTO player_state (id, updated_at) VALUES (2, ?)",
                (utc_now_iso(),),
            )


def test_foreign_key_cascades_and_set_null(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.init_schema()

    media = db.upsert_media(
        title="Video Demo",
        filepath=str(tmp_path / "video.mp4"),
        stage="cast",
        media_type="video",
        file_size=1024,
        file_mtime=123.0,
        duration_sec=10.0,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready",
    )

    now = utc_now_iso()
    with db.connection() as conn:
        cur = conn.execute(
            "INSERT INTO playlists (name, created_at, updated_at) VALUES (?, ?, ?)",
            ("Viernes", now, now),
        )
        playlist_id = cur.lastrowid
        conn.execute(
            "INSERT INTO playlist_items (playlist_id, media_id, position) VALUES (?, ?, 0)",
            (playlist_id, media.id),
        )
        conn.execute(
            """
            INSERT INTO conversion_jobs (
                media_id, source_path, target_path, action, status, created_at
            )
            VALUES (?, '/raw/a.mkv', '/cast/a.mp4', 'remux', 'done', ?)
            """,
            (media.id, now),
        )

    with db.connection() as conn:
        conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
        remaining_items = conn.execute("SELECT COUNT(*) FROM playlist_items").fetchone()[0]
    assert int(remaining_items) == 0

    with db.connection() as conn:
        conn.execute("DELETE FROM media_files WHERE id = ?", (media.id,))
        job_media_id = conn.execute("SELECT media_id FROM conversion_jobs").fetchone()[0]
    assert job_media_id is None


def test_upsert_preserves_id_priority_active_and_filters(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.init_schema()

    ad = db.upsert_media(
        title="Promo Cerveza",
        filepath=str(tmp_path / "promo.mp4"),
        stage="cast",
        media_type="ad",
        file_size=500,
        file_mtime=10.0,
        duration_sec=30.0,
        width=1920,
        height=1080,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready",
        ad_priority=3,
        active=False,
    )

    updated = db.upsert_media(
        title="Promo Cerveza HD",
        filepath=str(tmp_path / "promo.mp4"),
        stage="cast",
        media_type="ad",
        file_size=900,
        file_mtime=20.0,
        duration_sec=30.0,
        width=1920,
        height=1080,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready",
        ad_priority=1,
        active=True,
    )

    assert updated.id == ad.id
    assert updated.title == "Promo Cerveza HD"
    assert updated.ad_priority == 3
    assert updated.active is False
    assert len(db.list_media(stage="cast", media_type="ad", search="cerveza")) == 1
    assert len(db.list_media(stage="raw")) == 0
