"""Tests del escáner multimedia con caché (`app.scanner`)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app import scanner
from app.database import Database


async def _run_ffmpeg(*args: str) -> None:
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
    rc = await proc.wait()
    assert rc == 0, f"ffmpeg failed with code {rc}: {args}"


async def test_scan_all_classification_cache_and_reconcile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media_root = tmp_path / "media"
    videos_cast = media_root / "videos" / "cast"
    videos_raw = media_root / "videos" / "raw"
    videos_backup = media_root / "videos" / "backup"
    ads_cast = media_root / "anuncios" / "cast"
    ads_raw = media_root / "anuncios" / "raw"
    ads_backup = media_root / "anuncios" / "backup"
    thumbs = media_root / ".thumbs"

    for d in (videos_cast, videos_raw, videos_backup, ads_cast, ads_raw, ads_backup, thumbs):
        d.mkdir(parents=True, exist_ok=True)

    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings(
        {
            "videos_cast_folder": str(videos_cast),
            "videos_raw_folder": str(videos_raw),
            "videos_backup_folder": str(videos_backup),
            "ads_cast_folder": str(ads_cast),
            "ads_raw_folder": str(ads_raw),
            "ads_backup_folder": str(ads_backup),
            "thumbnails_folder": str(thumbs),
        }
    )

    lavfi = [
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=160x120:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=1",
    ]

    # 1. Vídeo listo en cast/
    await _run_ffmpeg(
        *lavfi,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(videos_cast / "listo.mp4"),
    )
    # 2. Vídeo en raw/ listo para mover directo
    await _run_ffmpeg(
        *lavfi,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(videos_raw / "mover.mp4"),
    )
    # 3. Vídeo MKV en raw/ con códecs compatibles (needs_remux)
    await _run_ffmpeg(
        *lavfi,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        str(videos_raw / "remux.mkv"),
    )
    # 4. Anuncio AVI en raw/ con códecs incompatibles (needs_conversion)
    await _run_ffmpeg(
        *lavfi,
        "-c:v",
        "mpeg4",
        "-c:a",
        "mp2",
        str(ads_raw / "convertir.avi"),
    )
    # Temporal que debe ignorarse
    (videos_raw / "ignorar.tmp.mp4").write_bytes(b"temp")

    summary = await scanner.scan_all(db)
    assert summary.scanned == 4
    assert summary.probed == 4
    assert summary.cached_hits == 0
    assert summary.removed == 0
    assert summary.errors == 0

    by_name = {Path(m.filepath).name: m for m in db.list_media()}
    assert set(by_name) == {"listo.mp4", "mover.mp4", "remux.mkv", "convertir.avi"}

    assert by_name["listo.mp4"].stage == "cast"
    assert by_name["listo.mp4"].format_status == "ready"
    assert by_name["listo.mp4"].faststart is True
    assert by_name["listo.mp4"].duration_sec is not None and by_name["listo.mp4"].duration_sec > 0
    assert by_name["listo.mp4"].thumbnail_path is not None
    assert (thumbs / by_name["listo.mp4"].thumbnail_path).is_file()

    assert by_name["mover.mp4"].stage == "raw"
    assert by_name["mover.mp4"].format_status == "ready_to_move"
    assert by_name["mover.mp4"].faststart is True

    assert by_name["remux.mkv"].stage == "raw"
    assert by_name["remux.mkv"].format_status == "needs_remux"
    assert by_name["remux.mkv"].faststart is False

    assert by_name["convertir.avi"].stage == "raw"
    assert by_name["convertir.avi"].media_type == "ad"
    assert by_name["convertir.avi"].format_status == "needs_conversion"

    # Re-escaneo: debe acertar 100 % en caché sin invocar probe_media
    async def _fail_probe(_path: Path) -> None:
        raise AssertionError("probe_media no debería llamarse en cache hit")

    monkeypatch.setattr(scanner, "probe_media", _fail_probe)
    cached_summary = await scanner.scan_all(db)
    assert cached_summary.scanned == 4
    assert cached_summary.cached_hits == 4
    assert cached_summary.probed == 0

    # Reconciliación tras borrado
    (videos_raw / "remux.mkv").unlink()
    reconcile_summary = await scanner.scan_all(db)
    assert reconcile_summary.scanned == 3
    assert reconcile_summary.removed == 1
    assert "remux.mkv" not in {Path(m.filepath).name for m in db.list_media()}
