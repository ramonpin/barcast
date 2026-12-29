"""Tests de streaming HTTP Range (`/stream`), miniaturas (`/thumbs`) y `/qr.svg`."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def _setup_media_dirs(app, tmp_path: Path) -> dict[str, Path]:
    media_root = tmp_path / "media"
    dirs = {
        "videos_cast": media_root / "videos" / "cast",
        "videos_raw": media_root / "videos" / "raw",
        "videos_backup": media_root / "videos" / "backup",
        "ads_cast": media_root / "anuncios" / "cast",
        "ads_raw": media_root / "anuncios" / "raw",
        "ads_backup": media_root / "anuncios" / "backup",
        "thumbs": media_root / ".thumbs",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    app.state.db.set_settings(
        {
            "videos_cast_folder": str(dirs["videos_cast"]),
            "videos_raw_folder": str(dirs["videos_raw"]),
            "videos_backup_folder": str(dirs["videos_backup"]),
            "ads_cast_folder": str(dirs["ads_cast"]),
            "ads_raw_folder": str(dirs["ads_raw"]),
            "ads_backup_folder": str(dirs["ads_backup"]),
            "thumbnails_folder": str(dirs["thumbs"]),
        }
    )
    return dirs


def _insert_media(app, *, title: str, filepath: Path, stage: str, thumb: str | None = None):
    return app.state.db.upsert_media(
        title=title,
        filepath=str(filepath.resolve()),
        stage=stage,
        media_type="video",
        file_size=filepath.stat().st_size if filepath.exists() else 0,
        file_mtime=1.0,
        duration_sec=10.0,
        width=640,
        height=360,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready" if stage == "cast" else "needs_conversion",
        thumbnail_path=thumb,
    )


def test_stream_get_head_and_byte_ranges(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    payload = bytes(range(256)) * 4  # 1024 bytes

    with TestClient(app) as client:
        dirs = _setup_media_dirs(app, tmp_path)
        video_path = dirs["videos_cast"] / "demo.mp4"
        video_path.write_bytes(payload)
        media = _insert_media(app, title="Demo", filepath=video_path, stage="cast")

        head = client.head(f"/stream/{media.id}")
        assert head.status_code == 200
        assert head.headers["accept-ranges"] == "bytes"
        assert head.headers["content-length"] == str(len(payload))
        assert head.content == b""

        full = client.get(f"/stream/{media.id}")
        assert full.status_code == 200
        assert full.content == payload

        partial = client.get(f"/stream/{media.id}", headers={"Range": "bytes=0-99"})
        assert partial.status_code == 206
        assert partial.headers["content-range"] == f"bytes 0-99/{len(payload)}"
        assert partial.headers["content-length"] == "100"
        assert partial.content == payload[:100]

        open_end = client.get(f"/stream/{media.id}", headers={"Range": "bytes=1000-"})
        assert open_end.status_code == 206
        assert open_end.headers["content-range"] == f"bytes 1000-1023/{len(payload)}"
        assert open_end.content == payload[1000:]

        suffix = client.get(f"/stream/{media.id}", headers={"Range": "bytes=-50"})
        assert suffix.status_code == 206
        assert suffix.headers["content-range"] == f"bytes 974-1023/{len(payload)}"
        assert suffix.content == payload[-50:]

        oob = client.get(f"/stream/{media.id}", headers={"Range": "bytes=999999-1000000"})
        assert oob.status_code == 416
        assert oob.headers["content-range"] == f"bytes */{len(payload)}"


def test_stream_blocks_raw_and_path_escape(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        dirs = _setup_media_dirs(app, tmp_path)
        raw_path = dirs["videos_raw"] / "secret.mp4"
        raw_path.write_bytes(b"raw-content")
        raw_media = _insert_media(app, title="Raw", filepath=raw_path, stage="raw")
        assert client.get(f"/stream/{raw_media.id}").status_code == 403

        outside_path = tmp_path / "outside.mp4"
        outside_path.write_bytes(b"outside")
        escaped_media = _insert_media(app, title="Escaped", filepath=outside_path, stage="cast")
        assert client.get(f"/stream/{escaped_media.id}").status_code == 403

        assert client.get("/stream/99999").status_code == 404


def test_thumbs_and_qr_svg(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        dirs = _setup_media_dirs(app, tmp_path)
        video_path = dirs["videos_cast"] / "demo.mp4"
        video_path.write_bytes(b"mp4")
        thumb_file = dirs["thumbs"] / "ok.jpg"
        thumb_file.write_bytes(b"\xff\xd8\xff\xe0jpeg")
        outside_thumb = tmp_path / "outside.jpg"
        outside_thumb.write_bytes(b"\xff\xd8\xffbad")

        media_ok = _insert_media(app, title="OK", filepath=video_path, stage="cast", thumb="ok.jpg")
        resp = client.get(f"/thumbs/{media_ok.id}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        assert resp.content == b"\xff\xd8\xff\xe0jpeg"

        video_bad = dirs["videos_cast"] / "bad.mp4"
        video_bad.write_bytes(b"mp4")
        media_bad = _insert_media(
            app,
            title="Bad",
            filepath=video_bad,
            stage="cast",
            thumb="../../outside.jpg",
        )
        assert client.get(f"/thumbs/{media_bad.id}").status_code == 403
        assert client.get("/thumbs/99999").status_code == 404

        app.state.db.set_settings({"server_advertise_host": "192.168.50.10", "server_port": "8080"})
        qr_resp = client.get("/qr.svg")
        assert qr_resp.status_code == 200
        assert "image/svg+xml" in qr_resp.headers["content-type"]
        assert "<svg" in qr_resp.text
        assert "http://192.168.50.10:8080/m" in qr_resp.text

        # Con chromecast_ip loopback y sin override manual, el QR no usa 127.0.0.1 ni localhost
        app.state.db.set_settings(
            {"server_advertise_host": "", "chromecast_ip": "127.0.0.1", "server_port": "8000"}
        )
        qr_lan = client.get("/qr.svg")
        assert qr_lan.status_code == 200
        assert "http://127.0.0.1:" not in qr_lan.text
        assert "http://localhost:" not in qr_lan.text


def test_custom_receiver_html_and_stream_cors(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        rx = client.get("/receiver")
        assert rx.status_code == 200
        assert "text/html" in rx.headers["content-type"]
        assert rx.headers["cache-control"] == "no-store"
        assert 'id="barcast-video"' in rx.text
        assert "setMediaElement" in rx.text
        assert "urn:x-cast:com.barcast.control" in rx.text
        assert "cast-media-player" not in rx.text

        dirs = _setup_media_dirs(app, tmp_path)
        video_path = dirs["videos_cast"] / "cors.mp4"
        video_path.write_bytes(b"0123456789")
        media = _insert_media(app, title="CORS", filepath=video_path, stage="cast")

        preflight = client.options(f"/stream/{media.id}")
        assert preflight.status_code == 204
        assert preflight.headers["access-control-allow-origin"] == "*"
        assert "Range" in preflight.headers["access-control-allow-headers"]

        head = client.head(f"/stream/{media.id}")
        assert head.status_code == 200
        assert head.headers["access-control-allow-origin"] == "*"
        assert "Content-Range" in head.headers["access-control-expose-headers"]

        full = client.get(f"/stream/{media.id}")
        assert full.status_code == 200
        assert full.headers["access-control-allow-origin"] == "*"
        assert "Accept-Ranges" in full.headers["access-control-expose-headers"]
