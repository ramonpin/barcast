"""Tests de recuperación tras caída (`run_crash_recovery`) en el `lifespan`."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.database import Database, utc_now_iso
from app.main import create_app


def test_crash_recovery_cleans_orphans_jobs_and_preserves_state(tmp_path: Path) -> None:
    db_path = tmp_path / "barcast.db"
    media_root = tmp_path / "media"
    videos_cast = media_root / "videos" / "cast"
    videos_raw = media_root / "videos" / "raw"
    ads_cast = media_root / "anuncios" / "cast"
    ads_raw = media_root / "anuncios" / "raw"
    for d in (videos_cast, videos_raw, ads_cast, ads_raw):
        d.mkdir(parents=True, exist_ok=True)

    # Archivos huérfanos que deben eliminarse
    (videos_cast / "parcial.tmp.mp4").write_bytes(b"orphan1")
    (ads_cast / "anuncio.tmp.mp4").write_bytes(b"orphan2")
    (videos_raw / "subida.upload.tmp").write_bytes(b"orphan3")
    (ads_raw / "promo.upload.tmp").write_bytes(b"orphan4")
    # Archivos legítimos que deben mantenerse
    legit_video = videos_cast / "real.mp4"
    legit_video.write_bytes(b"real")

    db = Database(db_path)
    db.init_schema()
    db.set_settings(
        {
            "videos_cast_folder": str(videos_cast),
            "videos_raw_folder": str(videos_raw),
            "ads_cast_folder": str(ads_cast),
            "ads_raw_folder": str(ads_raw),
            "videos_backup_folder": str(media_root / "videos" / "backup"),
            "ads_backup_folder": str(media_root / "anuncios" / "backup"),
            "thumbnails_folder": str(media_root / ".thumbs"),
        }
    )

    m_cast = db.upsert_media(
        title="Real",
        filepath=str(legit_video.resolve()),
        stage="cast",
        media_type="video",
        file_size=4,
        file_mtime=1.0,
        duration_sec=100.0,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready",
    )
    m_raw = db.upsert_media(
        title="EnConversion",
        filepath=str((videos_raw / "x.mkv").resolve()),
        stage="raw",
        media_type="video",
        file_size=10,
        file_mtime=1.0,
        duration_sec=60.0,
        width=1280,
        height=720,
        video_codec="hevc",
        pix_fmt="yuv420p",
        audio_codec="ac3",
        faststart=False,
        format_status="converting",
    )

    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO conversion_jobs (
                media_id, source_path, target_path, action, status, created_at
            )
            VALUES (?, '/raw/x.mkv', '/cast/x.mp4', 'convert', 'running', ?)
            """,
            (m_raw.id, utc_now_iso()),
        )

    db.enqueue_media(m_cast.id, source="playlist")
    db.update_player_state(
        base_volume=0.62,
        videos_since_last_ad=2,
        shuffle_bag_json="[1, 2]",
    )

    app = create_app(db_path=db_path, scan_on_startup=False, use_mock_cast=True)
    with TestClient(app):
        report = app.state.recovery_report
        assert report.removed_tmp_files == 4
        assert report.failed_jobs == 1
        assert report.queue_items_restored == 1

        assert not (videos_cast / "parcial.tmp.mp4").exists()
        assert not (ads_cast / "anuncio.tmp.mp4").exists()
        assert not (videos_raw / "subida.upload.tmp").exists()
        assert not (ads_raw / "promo.upload.tmp").exists()
        assert legit_video.exists()

        with db.connection() as conn:
            job_row = conn.execute("SELECT status, error_msg FROM conversion_jobs").fetchone()
        assert job_row["status"] == "failed"
        assert "reinicio" in job_row["error_msg"].lower()

        recovered_raw = db.get_media_by_id(m_raw.id)
        assert recovered_raw is not None and recovered_raw.format_status == "needs_conversion"

        state = db.get_player_state()
        assert state.base_volume == 0.62
        assert state.videos_since_last_ad == 2
        assert state.shuffle_bag_json == "[1, 2]"
