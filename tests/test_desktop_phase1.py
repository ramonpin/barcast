"""Tests HTTP de la Fase 1 (rutas escritorio, modo UI por cookie, OSK y Datastar)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def _make_app(tmp_path: Path):
    return create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False)


def test_all_tabs_and_local_static_assets(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        for path in ("/", "/playlists", "/library", "/ads", "/settings"):
            resp = client.get(path)
            assert resp.status_code == 200, f"GET {path} falló"
            body = resp.text
            assert "/static/datastar.js" in body
            assert "cdn.jsdelivr.net" not in body
            assert "unpkg.com" not in body
            assert 'id="barcast-osk"' in body

        for asset in ("/static/datastar.js", "/static/desktop.css", "/static/osk.js"):
            resp = client.get(asset)
            assert resp.status_code == 200
            assert len(resp.content) > 0


def test_ui_mode_cookie_persistence_and_open_redirect_guard(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        resp = client.get("/")
        assert 'data-ui-mode="4_3_touch"' in resp.text

        switch = client.post(
            "/ui-mode",
            data={"mode": "16_9_mouse", "next": "/library"},
            follow_redirects=False,
        )
        assert switch.status_code == 303
        assert switch.headers["location"] == "/library"
        assert "barcast_ui_mode=16_9_mouse" in switch.headers.get("set-cookie", "")

        after = client.get("/library")
        assert 'data-ui-mode="16_9_mouse"' in after.text

        # Intento de redirección externa se sanea a "/"
        evil = client.post(
            "/ui-mode",
            data={"mode": "4_3_touch", "next": "//evil.example/phish"},
            follow_redirects=False,
        )
        assert evil.status_code == 303
        assert evil.headers["location"] == "/"


def test_library_raw_invariant_and_datastar_sse_patches(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        db = app.state.db
        db.set_settings(
            {
                "videos_cast_folder": str(media_root / "videos" / "cast"),
                "videos_raw_folder": str(media_root / "videos" / "raw"),
                "videos_backup_folder": str(media_root / "videos" / "backup"),
                "ads_cast_folder": str(media_root / "anuncios" / "cast"),
                "ads_raw_folder": str(media_root / "anuncios" / "raw"),
                "ads_backup_folder": str(media_root / "anuncios" / "backup"),
                "thumbnails_folder": str(media_root / ".thumbs"),
            }
        )
        db.upsert_media(
            title="Rock Listo",
            filepath=str(media_root / "videos" / "cast" / "rock.mp4"),
            stage="cast",
            media_type="video",
            file_size=1000,
            file_mtime=1.0,
            duration_sec=120.0,
            width=1920,
            height=1080,
            video_codec="h264",
            pix_fmt="yuv420p",
            audio_codec="aac",
            faststart=True,
            format_status="ready",
        )
        db.upsert_media(
            title="Video Crudo Pendiente",
            filepath=str(media_root / "videos" / "raw" / "crudo.mkv"),
            stage="raw",
            media_type="video",
            file_size=2000,
            file_mtime=2.0,
            duration_sec=60.0,
            width=1280,
            height=720,
            video_codec="hevc",
            pix_fmt="yuv420p",
            audio_codec="ac3",
            faststart=False,
            format_status="needs_conversion",
        )

        page = client.get("/library")
        assert page.status_code == 200
        assert 'id="library-search"' in page.text
        assert "Rock Listo" in page.text
        assert "Video Crudo Pendiente" in page.text
        assert "Requiere conversión" in page.text
        # Invariante: ítems cast/ sí tienen + Cola y Reproducir; en la vista raw/ nunca aparecen
        assert "+ Cola" in page.text
        assert "Reproducir</button>" in page.text  # Presente para el ítem cast/

        # Filtro vía señales Datastar (como envía datastar.js)
        signals_param = json.dumps({"search": "Crudo", "filter": "raw"})
        list_resp = client.get(
            "/library/list",
            params={"datastar": signals_param},
            headers={"Datastar-Request": "true"},
        )
        assert list_resp.status_code == 200
        assert "text/event-stream" in list_resp.headers["content-type"]
        assert "datastar-patch-elements" in list_resp.text
        assert "Video Crudo Pendiente" in list_resp.text
        assert "Rock Listo" not in list_resp.text
        # En la vista filtrada de raw/ no debe aparecer ningún botón Reproducir ni + Cola
        assert "Reproducir</button>" not in list_resp.text
        assert "+ Cola" not in list_resp.text
        # Nunca debe reemplazar el <input> de búsqueda ni el OSK
        assert 'id="library-search"' not in list_resp.text
        assert 'id="barcast-osk"' not in list_resp.text

        # Fallback por query params sin cabecera Datastar-Request
        fallback_resp = client.get("/library/list", params={"search": "Rock", "filter": "all"})
        assert fallback_resp.status_code == 200
        assert "Rock Listo" in fallback_resp.text
        assert "Video Crudo Pendiente" not in fallback_resp.text

        # Escaneo SSE
        scan_resp = client.post(
            "/library/scan",
            json={"search": "", "filter": "all"},
            headers={"Datastar-Request": "true"},
        )
        assert scan_resp.status_code == 200
        assert "text/event-stream" in scan_resp.headers["content-type"]
        assert "datastar-patch-elements" in scan_resp.text
        assert 'id="library-stats"' in scan_resp.text
        assert 'id="library-list-container"' in scan_resp.text
        assert 'id="library-search"' not in scan_resp.text


def test_settings_ui_form_uses_text_numeric_and_saves(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with TestClient(app) as client:
        page = client.get("/settings")
        assert page.status_code == 200
        assert 'type="text"' in page.text
        assert 'inputmode="numeric"' in page.text

        save = client.post(
            "/settings/ui",
            data={"default_ui_mode": "16_9_mouse", "server_port": "8080"},
            follow_redirects=False,
        )
        assert save.status_code == 303
        assert save.headers["location"] == "/settings?saved=1"

        settings = app.state.db.get_settings()
        assert settings["default_ui_mode"] == "16_9_mouse"
        assert settings["server_port"] == "8080"
        assert settings["osk_auto_open"] == "0"
