"""Tests reales con FFmpeg del conversor `raw/` → `cast/` (`app.converter`)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.converter import ConverterService, deduplicate_path
from app.database import Database
from app.mp4_inspect import has_faststart
from app.scanner import ensure_media_directories, probe_media, scan_all


async def _ffmpeg(*args: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert await proc.wait() == 0


def _setup_db(tmp_path: Path) -> tuple[Database, dict[str, Path]]:
    root = tmp_path / "media"
    dirs = {
        "videos_raw": root / "videos" / "raw",
        "videos_cast": root / "videos" / "cast",
        "videos_backup": root / "videos" / "backup",
        "ads_raw": root / "anuncios" / "raw",
        "ads_cast": root / "anuncios" / "cast",
        "ads_backup": root / "anuncios" / "backup",
        "thumbs": root / ".thumbs",
    }
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings(
        {
            "videos_raw_folder": str(dirs["videos_raw"]),
            "videos_cast_folder": str(dirs["videos_cast"]),
            "videos_backup_folder": str(dirs["videos_backup"]),
            "ads_raw_folder": str(dirs["ads_raw"]),
            "ads_cast_folder": str(dirs["ads_cast"]),
            "ads_backup_folder": str(dirs["ads_backup"]),
            "thumbnails_folder": str(dirs["thumbs"]),
            "converter_max_height": "160",
            "converter_crf": "28",
        }
    )
    ensure_media_directories(db.get_settings())
    return db, dirs


async def test_move_remux_convert_dedup_and_post_actions(tmp_path: Path) -> None:
    db, dirs = _setup_db(tmp_path)
    lavfi = [
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=320x240:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=1",
    ]
    lavfi_small = [
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=160x120:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=1",
    ]

    # 1. ready_to_move + colisión preexistente en cast/
    (dirs["videos_cast"] / "mover.mp4").write_bytes(b"existing-file")
    await _ffmpeg(
        *lavfi_small,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(dirs["videos_raw"] / "mover.mp4"),
    )
    # 2. needs_remux (MKV compatible)
    await _ffmpeg(
        *lavfi_small,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(dirs["videos_raw"] / "remux.mkv"),
    )
    # 3. needs_conversion (AVI mpeg4/mp2 320x240 -> h264 yuv420p aac height<=160)
    await _ffmpeg(
        *lavfi,
        "-c:v",
        "mpeg4",
        "-c:a",
        "mp2",
        str(dirs["ads_raw"] / "promo.avi"),
    )

    await scan_all(db, generate_thumbs=False)
    by_name = {Path(m.filepath).name: m for m in db.list_media(stage="raw")}
    assert by_name["mover.mp4"].format_status == "ready_to_move"
    assert by_name["remux.mkv"].format_status == "needs_remux"
    assert by_name["promo.avi"].format_status == "needs_conversion"

    converter = ConverterService(db)

    # 1) MOVE con move_to_backup y deduplicación -> mover (2).mp4
    job_move = converter.enqueue_media(by_name["mover.mp4"].id)
    assert job_move.action == "move"
    done_move = await converter.process_next_job()
    assert done_move is not None and done_move.status == "done"
    assert Path(done_move.target_path).name == "mover (2).mp4"
    assert (dirs["videos_cast"] / "mover.mp4").read_bytes() == b"existing-file"
    assert not (dirs["videos_raw"] / "mover.mp4").exists()
    assert (dirs["videos_backup"] / "mover.mp4").exists()
    promoted_move = db.get_media_by_id(by_name["mover.mp4"].id)
    assert promoted_move is not None
    assert promoted_move.stage == "cast"
    assert promoted_move.format_status == "ready"
    assert promoted_move.thumbnail_path is not None

    # 2) REMUX con delete
    db.set_setting("raw_post_action", "delete")
    job_remux = converter.enqueue_media(by_name["remux.mkv"].id)
    assert job_remux.action == "remux"
    done_remux = await converter.process_next_job()
    assert done_remux is not None and done_remux.status == "done"
    remux_out = Path(done_remux.target_path)
    assert remux_out.is_file()
    assert has_faststart(remux_out) is True
    assert not (dirs["videos_raw"] / "remux.mkv").exists()
    assert not (dirs["videos_backup"] / "remux.mkv").exists()

    # 3) CONVERT (escalado <= 160, H.264 yuv420p, AAC, faststart)
    job_conv = converter.enqueue_media(by_name["promo.avi"].id)
    assert job_conv.action == "convert"
    done_conv = await converter.process_next_job()
    assert done_conv is not None and done_conv.status == "done"
    conv_out = Path(done_conv.target_path)
    assert conv_out.parent == dirs["ads_cast"].resolve()
    assert has_faststart(conv_out) is True
    probe = await probe_media(conv_out)
    assert probe is not None
    assert probe.video_codec == "h264"
    assert probe.pix_fmt == "yuv420p"
    assert probe.audio_codec == "aac"
    assert probe.height is not None and probe.height <= 160


async def test_cancel_queued_and_running_job_cleans_tmp(tmp_path: Path) -> None:
    db, dirs = _setup_db(tmp_path)
    # Vídeo más largo (6s) para poder cancelarlo mientras FFmpeg codifica
    await _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=6:size=320x240:rate=24",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=6",
        "-c:v",
        "mpeg4",
        "-c:a",
        "mp2",
        str(dirs["videos_raw"] / "largo.avi"),
    )
    await scan_all(db, generate_thumbs=False)
    media = db.list_media(stage="raw")[0]

    converter = ConverterService(db)
    queued_job = converter.enqueue_media(media.id)
    assert await converter.cancel_job(queued_job.id) is True
    cancelled_queued = db.get_conversion_job(queued_job.id)
    assert cancelled_queued is not None and cancelled_queued.status == "cancelled"

    running_job = converter.enqueue_media(media.id)
    task = asyncio.create_task(converter.process_next_job())
    await asyncio.sleep(0.15)
    assert await converter.cancel_job(running_job.id) is True
    finished = await task
    assert finished is not None and finished.status == "cancelled"
    assert list(dirs["videos_cast"].glob("*.tmp.mp4")) == []
    restored = db.get_media_by_id(media.id)
    assert restored is not None and restored.format_status == "needs_conversion"


def test_deduplicate_path_helper(tmp_path: Path) -> None:
    (tmp_path / "clip.mp4").write_bytes(b"1")
    (tmp_path / "clip (2).mp4").write_bytes(b"2")
    assert deduplicate_path(tmp_path, "clip.mp4").name == "clip (3).mp4"
