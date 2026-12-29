"""Test end-to-end: subida de anuncio bruto → conversión FFmpeg → emisión con inyección."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.chromecast import MediaPlaybackStatus
from app.main import create_app


async def _make_video(dest: Path, *, codec: str, audio: str, faststart: bool = False) -> None:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=160x120:rate=10",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=1",
        "-c:v",
        codec,
        "-c:a",
        audio,
    ]
    if codec == "libx264":
        cmd.extend(["-pix_fmt", "yuv420p"])
    if faststart:
        cmd.extend(["-movflags", "+faststart"])
    cmd.append(str(dest))
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert await proc.wait() == 0


async def test_e2e_upload_convert_stream_and_inject_ad(tmp_path: Path) -> None:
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

    # Preparar 1 vídeo listo en videos/cast/ y 1 anuncio .avi en bruto para subir
    video_path = dirs["videos_cast"] / "principal.mp4"
    ad_source = tmp_path / "promo_bruto.avi"
    await _make_video(video_path, codec="libx264", audio="aac", faststart=True)
    await _make_video(ad_source, codec="mpeg4", audio="mp2", faststart=False)

    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        db = app.state.db
        db.set_settings(
            {
                "videos_raw_folder": str(dirs["videos_raw"]),
                "videos_cast_folder": str(dirs["videos_cast"]),
                "videos_backup_folder": str(dirs["videos_backup"]),
                "ads_raw_folder": str(dirs["ads_raw"]),
                "ads_cast_folder": str(dirs["ads_cast"]),
                "ads_backup_folder": str(dirs["ads_backup"]),
                "thumbnails_folder": str(dirs["thumbs"]),
                "ads_enabled": "1",
                "ads_mode": "every_n",
                "ads_every_n": "1",
                "ads_count_per_break": "1",
                "ads_skip_short_videos_enabled": "0",
                "server_advertise_host": "127.0.0.1",
            }
        )

        # Subir anuncio en bruto desde /m/converter/upload con auto_process=1
        upload = client.post(
            "/m/converter/upload",
            data={"target_type": "ad", "auto_process": "1"},
            files={"file": ("promo_bruto.avi", ad_source.read_bytes(), "video/x-msvideo")},
            follow_redirects=False,
        )
        assert upload.status_code == 303

        # Esperar a que el worker en segundo plano complete la conversión
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            ads = db.list_active_cast_ads()
            if ads:
                break
            await asyncio.sleep(0.1)

        ads = db.list_active_cast_ads()
        assert len(ads) == 1
        converted_ad = ads[0]
        assert Path(converted_ad.filepath).parent == dirs["ads_cast"].resolve()

        # Verificar streaming HTTP Range 206 sobre el anuncio convertido
        partial = client.get(f"/stream/{converted_ad.id}", headers={"Range": "bytes=0-63"})
        assert partial.status_code == 206
        assert partial.headers["content-length"] == "64"

        # Crear playlist con el vídeo principal y activar en mock cast
        main_video = db.list_media(stage="cast", media_type="video")[0]
        pl = db.create_playlist("E2E", loop=False)
        db.add_playlist_item(pl.id, main_video.id)

        assert client.post(f"/playlists/{pl.id}/activate").status_code == 200
        sid = app.state.chromecast.get_media_status().media_session_id

        # Simular fin del vídeo principal -> el anuncio convertido entra automáticamente
        await app.state.player.process_media_status(
            MediaPlaybackStatus(player_state="IDLE", idle_reason="FINISHED", media_session_id=sid)
        )
        state = db.get_player_state()
        assert state.current_is_ad is True
        assert state.current_media_id == converted_ad.id
