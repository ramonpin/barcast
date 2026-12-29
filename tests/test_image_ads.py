"""Tests de anuncios como imágenes estáticas (escaneo, FFmpeg, rutas, SSE y E2E)."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app import scanner
from app.chromecast import MediaPlaybackStatus
from app.converter import ConverterService, sanitize_filename
from app.database import Database
from app.main import create_app
from app.mp4_inspect import has_faststart
from app.ui.desktop.converter_ui import render_converter_panel
from app.ui.mobile.converter_view import render_mobile_converter_content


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
    rc = await proc.wait()
    assert rc == 0, f"ffmpeg failed with code {rc}: {args}"


async def _make_image(
    dest: Path, *, size: str = "120x240", color: str = "blue", rgba: bool = False
) -> None:
    src = (
        f"color=c={color}@0.6:s={size}:d=0.1,format=rgba"
        if rgba
        else f"color=c={color}:s={size}:d=0.1"
    )
    await _ffmpeg("-f", "lavfi", "-i", src, "-frames:v", "1", str(dest))


async def _make_video(dest: Path) -> None:
    await _ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=160x120:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=1",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(dest),
    )


def _setup_dirs(tmp_path: Path) -> dict[str, Path]:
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
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    return dirs


def _apply_dir_settings(db: Database, dirs: dict[str, Path], **extra: str) -> None:
    settings = {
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
    settings.update(extra)
    db.set_settings(settings)


async def test_scan_images_in_ads_raw_isolation_and_cache(tmp_path: Path) -> None:
    dirs = _setup_dirs(tmp_path)
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    _apply_dir_settings(db, dirs, ads_image_duration_sec="12")

    await _make_image(dirs["ads_raw"] / "cartel.jpg", size="120x240", color="red")
    await _make_image(dirs["ads_raw"] / "logo.png", size="120x120", color="green", rgba=True)
    await _make_image(dirs["ads_raw"] / "promo.webp", size="160x120", color="yellow")
    # Imágenes fuera de anuncios/raw/ deben ignorarse
    await _make_image(dirs["videos_raw"] / "cover.jpg", size="120x120", color="white")
    await _make_image(dirs["ads_cast"] / "cover_cast.jpg", size="120x120", color="white")

    summary = await scanner.scan_all(db)
    assert summary.scanned == 3
    assert summary.probed == 3
    assert summary.errors == 0

    by_name = {Path(m.filepath).name: m for m in db.list_media()}
    assert set(by_name) == {"cartel.jpg", "logo.png", "promo.webp"}
    for name, item in by_name.items():
        assert item.media_type == "ad", name
        assert item.stage == "raw", name
        assert item.format_status == "needs_conversion", name
        assert item.duration_sec == 12.0, name
        assert item.thumbnail_path is not None, name
        assert (dirs["thumbs"] / item.thumbnail_path).is_file(), name

    # Personalizar duración y re-escanear: la caché debe preservar 7.0s
    cartel = by_name["cartel.jpg"]
    db.update_media_duration(cartel.id, 7.0)
    rescan = await scanner.scan_all(db)
    assert rescan.cached_hits == 3
    assert rescan.probed == 0
    refreshed = db.get_media_by_id(cartel.id)
    assert refreshed is not None and refreshed.duration_sec == 7.0


async def test_convert_vertical_and_rgba_images_to_16_9_mp4(tmp_path: Path) -> None:
    dirs = _setup_dirs(tmp_path)
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    _apply_dir_settings(db, dirs, ads_image_duration_sec="3", raw_post_action="move_to_backup")

    await _make_image(dirs["ads_raw"] / "vertical.jpg", size="120x240", color="purple")
    await _make_image(
        dirs["ads_raw"] / "transparente.png", size="120x120", color="orange", rgba=True
    )
    await scanner.scan_all(db, generate_thumbs=False)

    by_name = {Path(m.filepath).name: m for m in db.list_media(stage="raw")}
    db.update_media_duration(by_name["vertical.jpg"].id, 2.0)

    converter = ConverterService(db)
    job_v = converter.enqueue_media(by_name["vertical.jpg"].id)
    assert job_v.action == "convert"
    done_v = await converter.process_next_job()
    assert done_v is not None and done_v.status == "done"

    out_v = Path(done_v.target_path)
    assert out_v.parent == dirs["ads_cast"].resolve()
    assert out_v.suffix == ".mp4"
    assert has_faststart(out_v) is True
    assert not (dirs["ads_raw"] / "vertical.jpg").exists()
    assert (dirs["ads_backup"] / "vertical.jpg").exists()

    probe_v = await scanner.probe_media(out_v)
    assert probe_v is not None
    assert probe_v.video_codec == "h264"
    assert probe_v.pix_fmt == "yuv420p"
    assert probe_v.audio_codec == "aac"
    assert probe_v.width == 284 and probe_v.height == 160
    assert probe_v.duration_sec is not None and abs(probe_v.duration_sec - 2.0) <= 0.5

    # PNG RGBA con raw_post_action=delete
    db.set_setting("raw_post_action", "delete")
    converter.enqueue_media(by_name["transparente.png"].id)
    done_p = await converter.process_next_job()
    assert done_p is not None and done_p.status == "done"
    out_p = Path(done_p.target_path)
    assert has_faststart(out_p) is True
    assert not (dirs["ads_raw"] / "transparente.png").exists()
    assert not (dirs["ads_backup"] / "transparente.png").exists()

    probe_p = await scanner.probe_media(out_p)
    assert probe_p is not None
    assert probe_p.video_codec == "h264"
    assert probe_p.pix_fmt == "yuv420p"
    assert probe_p.audio_codec == "aac"
    assert probe_p.width == 284 and probe_p.height == 160
    assert probe_p.duration_sec is not None and abs(probe_p.duration_sec - 3.0) <= 0.5


async def test_upload_duration_endpoints_settings_and_no_input_invariant(tmp_path: Path) -> None:
    sample_jpg = tmp_path / "sample.jpg"
    sample_png = tmp_path / "sample.png"
    sample_mp4 = tmp_path / "video.mp4"
    await _make_image(sample_jpg, size="120x120", color="red")
    await _make_image(sample_png, size="120x120", color="blue", rgba=True)
    await _make_video(sample_mp4)

    # sanitize_filename solo permite imágenes cuando allow_images=True
    assert sanitize_filename("cartel.JPG", allow_images=True) == "cartel.jpg"
    try:
        sanitize_filename("cartel.jpg", allow_images=False)
    except ValueError:
        pass
    else:
        raise AssertionError("sanitize_filename debería rechazar imágenes sin allow_images")

    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        db = app.state.db
        dirs = _setup_dirs(tmp_path)
        _apply_dir_settings(db, dirs)

        # Rechazo de imagen con target_type=video -> 422
        assert (
            client.post(
                "/library/upload",
                data={"target_type": "video"},
                files={"file": ("foto.jpg", sample_jpg.read_bytes(), "image/jpeg")},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/m/converter/upload",
                data={"target_type": "video"},
                files={"file": ("foto.png", sample_png.read_bytes(), "image/png")},
            ).status_code
            == 422
        )

        # Duración inválida -> 422
        for bad_dur in ("0", "301", "abc"):
            assert (
                client.post(
                    "/ads/upload",
                    data={"image_duration_sec": bad_dur},
                    files={"file": ("bad.jpg", sample_jpg.read_bytes(), "image/jpeg")},
                ).status_code
                == 422
            )

        # Ajustes de duración por defecto
        assert (
            client.post(
                "/settings/converter",
                data={"ads_image_duration_sec": "15"},
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert db.get_setting("ads_image_duration_sec") == "15"
        assert (
            client.post(
                "/settings/converter",
                data={"ads_image_duration_sec": "0"},
            ).status_code
            == 422
        )

        # Subida desde /library/upload con duración custom
        up_lib = client.post(
            "/library/upload",
            data={"target_type": "ad", "image_duration_sec": "7"},
            files={"file": ("lib_img.jpg", sample_jpg.read_bytes(), "image/jpeg")},
            follow_redirects=False,
        )
        assert up_lib.status_code == 303
        lib_media = db.get_media_by_filepath(str((dirs["ads_raw"] / "lib_img.jpg").resolve()))
        assert lib_media is not None and lib_media.duration_sec == 7.0

        # Subida desde /m/converter/upload sin duración -> usa default 15s
        up_mc = client.post(
            "/m/converter/upload",
            data={"target_type": "ad"},
            files={"file": ("mc_img.png", sample_png.read_bytes(), "image/png")},
            follow_redirects=False,
        )
        assert up_mc.status_code == 303
        mc_media = db.get_media_by_filepath(str((dirs["ads_raw"] / "mc_img.png").resolve()))
        assert mc_media is not None and mc_media.duration_sec == 15.0

        # Subida rápida desde /m/ads/upload con duración custom
        up_mads = client.post(
            "/m/ads/upload",
            data={"image_duration_sec": "9"},
            files={"file": ("mads_img.jpg", sample_jpg.read_bytes(), "image/jpeg")},
            follow_redirects=False,
        )
        assert up_mads.status_code == 303
        assert up_mads.headers["location"].startswith("/m/ads?uploaded=")
        mads_media = db.get_media_by_filepath(str((dirs["ads_raw"] / "mads_img.jpg").resolve()))
        assert mads_media is not None and mads_media.duration_sec == 9.0

        # Ajuste por endpoints delta/seconds en escritorio y móvil
        assert (
            client.post(
                f"/converter/media/{lib_media.id}/duration", params={"delta": 5}
            ).status_code
            == 200
        )
        assert db.get_media_by_id(lib_media.id).duration_sec == 12.0  # type: ignore[union-attr]
        assert (
            client.post(
                f"/m/converter/media/{lib_media.id}/duration",
                params={"seconds": 4},
            ).status_code
            == 200
        )
        assert db.get_media_by_id(lib_media.id).duration_sec == 4.0  # type: ignore[union-attr]
        assert (
            client.post(
                f"/converter/media/{lib_media.id}/duration",
                params={"seconds": 999},
            ).status_code
            == 422
        )
        assert (
            client.post("/converter/media/999999/duration", params={"delta": 5}).status_code == 404
        )

        # Un vídeo en videos/raw/ no admite ajuste de duración de imagen -> 403
        (dirs["videos_raw"] / "video.mp4").write_bytes(sample_mp4.read_bytes())
        await scanner.scan_all(db, generate_thumbs=False)
        vid_raw = db.get_media_by_filepath(str((dirs["videos_raw"] / "video.mp4").resolve()))
        assert vid_raw is not None
        assert (
            client.post(f"/converter/media/{vid_raw.id}/duration", params={"delta": 5}).status_code
            == 403
        )

        # Invariante SSE: #converter-panel y #mobile-converter-content NO contienen <input>
        raw_items = db.list_media(stage="raw")
        desktop_panel_html = str(render_converter_panel(raw_items))
        mobile_panel_html = str(
            render_mobile_converter_content(raw_items, db.get_media_counts(), str(tmp_path))
        )
        assert not re.search(r"<input\b", desktop_panel_html, re.IGNORECASE)
        assert not re.search(r"<input\b", mobile_panel_html, re.IGNORECASE)
        assert "Imagen → MP4" in desktop_panel_html
        assert "/duration?delta=-5" in desktop_panel_html
        assert "/duration?delta=5" in mobile_panel_html

        # Verificar que /ads, /m/ads y /settings exponen los nuevos formularios/campos
        assert 'action="/ads/upload"' in client.get("/ads").text
        assert 'action="/m/ads/upload"' in client.get("/m/ads").text
        assert 'name="ads_image_duration_sec"' in client.get("/settings").text


async def test_e2e_image_ad_upload_sse_stream_and_inject(tmp_path: Path) -> None:
    dirs = _setup_dirs(tmp_path)
    video_path = dirs["videos_cast"] / "principal.mp4"
    poster_src = tmp_path / "cartel_bar.png"
    await _make_video(video_path)
    await _make_image(poster_src, size="120x200", color="teal", rgba=True)

    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        db = app.state.db
        _apply_dir_settings(
            db,
            dirs,
            ads_enabled="1",
            ads_mode="every_n",
            ads_every_n="1",
            ads_count_per_break="1",
            ads_skip_short_videos_enabled="0",
            server_advertise_host="127.0.0.1",
        )
        bus = app.state.event_bus
        d_ads = bus.subscribe("desktop", "ads")
        m_ads = bus.subscribe("mobile", "ads")
        try:
            resp = client.post(
                "/ads/upload",
                data={"auto_process": "1", "image_duration_sec": "2"},
                files={"file": ("cartel_bar.png", poster_src.read_bytes(), "image/png")},
                follow_redirects=False,
            )
            assert resp.status_code == 303
            assert resp.headers["location"].startswith("/ads?uploaded=")

            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if db.list_active_cast_ads():
                    break
                await asyncio.sleep(0.1)

            ads = db.list_active_cast_ads()
            assert len(ads) == 1
            ad = ads[0]
            assert Path(ad.filepath).parent == dirs["ads_cast"].resolve()
            assert Path(ad.filepath).suffix == ".mp4"
            assert ad.duration_sec is not None and abs(ad.duration_sec - 2.0) <= 0.5

            # Notificación SSE disparada al promocionar anuncio en escritorio y móvil
            assert d_ads.queue.qsize() >= 1
            assert m_ads.queue.qsize() >= 1
        finally:
            bus.unsubscribe(d_ads)
            bus.unsubscribe(m_ads)

        # Streaming HTTP Range 206
        partial = client.get(f"/stream/{ad.id}", headers={"Range": "bytes=0-63"})
        assert partial.status_code == 206
        assert partial.headers["content-length"] == "64"

        # Activar playlist y simular fin de vídeo -> entra el anuncio de imagen
        main_video = db.list_media(stage="cast", media_type="video")[0]
        pl = db.create_playlist("E2E Img", loop=False)
        db.add_playlist_item(pl.id, main_video.id)
        assert client.post(f"/playlists/{pl.id}/activate").status_code == 200
        sid = app.state.chromecast.get_media_status().media_session_id

        await app.state.player.process_media_status(
            MediaPlaybackStatus(player_state="IDLE", idle_reason="FINISHED", media_session_id=sid)
        )
        state = db.get_player_state()
        assert state.current_is_ad is True
        assert state.current_media_id == ad.id
