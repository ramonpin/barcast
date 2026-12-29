"""Tests de las rutas y vistas independientes de la interfaz móvil (`/m`)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def _insert(app, tmp_path: Path, name: str, *, stage: str = "cast", media_type: str = "video"):
    return app.state.db.upsert_media(
        title=name,
        filepath=str(tmp_path / f"{name}.mp4"),
        stage=stage,
        media_type=media_type,
        file_size=120,
        file_mtime=1.0,
        duration_sec=90.0,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready" if stage == "cast" else "needs_conversion",
    )


def test_mobile_views_nav_no_osk_and_local_assets(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        for path in (
            "/m",
            "/m/player",
            "/m/playlists",
            "/m/playlists/new",
            "/m/ads",
            "/m/converter",
            "/m/settings",
        ):
            resp = client.get(path)
            assert resp.status_code == 200, f"GET {path} falló"
            body = resp.text
            assert "/static/mobile.css" in body
            assert "/static/datastar.js" in body
            # Sin OSK propio (usa teclado nativo iOS/Android)
            assert "osk.js" not in body
            assert 'id="barcast-osk"' not in body
            # 4 pestañas inferiores exactas + Ajustes en cabecera
            assert "Mando" in body
            assert "Listas" in body
            assert "Anuncios" in body
            assert "Conversor" in body
            assert 'href="/m/settings"' in body

        css = client.get("/static/mobile.css")
        assert css.status_code == 200
        assert "bottom-tab-bar" in css.text


def test_mobile_raw_invariant_playlists_ads_and_settings(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        v1 = _insert(app, tmp_path, "Video Uno")
        raw = _insert(app, tmp_path, "Crudo Pendiente", stage="raw")
        ad = _insert(app, tmp_path, "Promo Movil", media_type="ad")

        # Bloqueo estricto de archivos raw/ en /m
        assert client.post(f"/m/player/play/{raw.id}").status_code == 403
        assert client.post(f"/m/queue/add/{raw.id}").status_code == 403

        conv = client.get("/m/converter")
        assert conv.status_code == 200
        assert "Crudo Pendiente" in conv.text
        assert "+ Cola" not in conv.text
        assert "Reproducir</button>" not in conv.text

        # CRUD playlists móvil
        created = client.post(
            "/m/playlists",
            data={"name": "Lista Movil", "shuffle": "1", "loop": "1"},
            follow_redirects=False,
        )
        assert created.status_code == 303
        pl_id = int(created.headers["location"].rsplit("/", 1)[-1])
        assert (
            client.post(f"/m/playlists/{pl_id}/items", data={"media_id": raw.id}).status_code == 403
        )
        assert (
            client.post(
                f"/m/playlists/{pl_id}/items",
                data={"media_id": v1.id},
                follow_redirects=False,
            ).status_code
            == 303
        )
        assert client.get(f"/m/playlists/{pl_id}").status_code == 200
        assert client.post(f"/m/playlists/{pl_id}/activate").status_code == 200

        # Control de anuncios móvil
        save_ads = client.post(
            "/m/ads/settings",
            data={
                "ads_enabled": "1",
                "ads_mode": "every_n",
                "ads_every_n": "2",
                "ads_count_per_break": "1",
                "ads_interval_min": "15",
                "ads_probability": "30",
                "ads_cooldown_min": "0",
                "ads_cooldown_videos": "0",
                "ads_shuffle_bag": "1",
                "ads_skip_short_videos_enabled": "1",
                "ads_short_video_max_sec": "120",
                "ads_volume_adjust_enabled": "1",
                "ads_volume_delta_pct": "-10",
                "ads_schedule_start": "18:00",
                "ads_schedule_end": "02:30",
            },
            follow_redirects=False,
        )
        assert save_ads.status_code == 303
        assert client.post(f"/m/ads/{ad.id}/priority?priority=3").status_code == 200
        assert app.state.db.get_media_by_id(ad.id).ad_priority == 3
        assert client.post(f"/m/ads/{ad.id}/toggle").status_code == 200
        assert app.state.db.get_media_by_id(ad.id).active is False

        # Descubrimiento y conexión Chromecast en /m/settings + escaneo
        assert "Sala Principal" in client.post("/m/settings/chromecast/discover").text
        conn = client.post(
            "/m/settings/chromecast/connect",
            params={"name": "Sala Principal (Simulado)", "host": "127.0.0.1"},
        )
        assert conn.status_code == 200
        assert "Conectado" in conn.text
        assert client.post("/m/converter/scan").status_code == 200


def test_desktop_and_mobile_custom_receiver_app_id_settings(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        desktop_html = client.get("/settings")
        assert desktop_html.status_code == 200
        assert "/receiver" in desktop_html.text
        assert 'name="chromecast_app_id"' in desktop_html.text

        bad_desktop = client.post(
            "/settings/network",
            data={"server_advertise_host": "", "server_port": "8000", "chromecast_app_id": "BAD"},
        )
        assert bad_desktop.status_code == 422

        ok_desktop = client.post(
            "/settings/network",
            data={
                "server_advertise_host": "192.168.1.50",
                "server_port": "8000",
                "chromecast_app_id": "a1b2c3d4",
            },
            follow_redirects=False,
        )
        assert ok_desktop.status_code == 303
        assert app.state.db.get_setting("chromecast_app_id") == "A1B2C3D4"
        assert app.state.chromecast.get_app_id() == "A1B2C3D4"

        mobile_html = client.get("/m/settings")
        assert mobile_html.status_code == 200
        assert "http://192.168.1.50:8000/receiver" in mobile_html.text

        bad_mobile = client.post("/m/settings/receiver", data={"chromecast_app_id": "123"})
        assert bad_mobile.status_code == 422

        ok_mobile = client.post(
            "/m/settings/receiver",
            data={"chromecast_app_id": ""},
            follow_redirects=False,
        )
        assert ok_mobile.status_code == 303
        assert app.state.db.get_setting("chromecast_app_id") == ""
        assert app.state.chromecast.uses_custom_receiver is False
