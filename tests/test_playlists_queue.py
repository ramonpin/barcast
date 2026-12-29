"""Tests de integración de playlists, cola persistida y gestor de anuncios."""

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
        file_size=100,
        file_mtime=1.0,
        duration_sec=120.0,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready" if stage == "cast" else "needs_conversion",
    )


def test_playlists_crud_isolation_and_raw_rejection(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        v1 = _insert(app, tmp_path, "Uno")
        v2 = _insert(app, tmp_path, "Dos")
        raw = _insert(app, tmp_path, "Crudo", stage="raw")
        ad = _insert(app, tmp_path, "Promo", media_type="ad")

        # Crear playlist
        resp = client.post(
            "/playlists",
            data={"name": "Viernes Noche", "loop": "1"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        pl_url = resp.headers["location"]
        pl_id = int(pl_url.rsplit("/", 1)[-1])

        # Añadir vídeos cast/ OK; raw/ rechazado con 403
        assert client.post(f"/playlists/{pl_id}/items", data={"media_id": v1.id}).status_code == 200
        assert client.post(f"/playlists/{pl_id}/items", data={"media_id": v2.id}).status_code == 200
        assert (
            client.post(f"/playlists/{pl_id}/items", data={"media_id": raw.id}).status_code == 403
        )
        assert client.post(f"/queue/add/{raw.id}").status_code == 403

        # Activar playlist copia a playback_queue
        act = client.post(f"/playlists/{pl_id}/activate")
        assert act.status_code == 200
        assert len(app.state.db.list_queue()) == 2

        # Editar la cola activa (limpiar / añadir anuncio) NO altera playlist_items
        assert client.post(f"/player/inject-ad?ad_id={ad.id}").status_code == 200
        assert len(app.state.db.list_queue()) == 3
        assert len(app.state.db.get_playlist_items(pl_id)) == 2

        # Editar metadatos de la playlist y verificar páginas HTML
        assert client.get(f"/playlists/{pl_id}").status_code == 200
        assert client.get("/").status_code == 200


def test_ads_settings_toggle_and_priority(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        ad = _insert(app, tmp_path, "Promo Bar", media_type="ad")
        assert client.get("/ads").status_code == 200

        save = client.post(
            "/ads/settings",
            data={
                "ads_enabled": "1",
                "ads_mode": "interval_min",
                "ads_every_n": "4",
                "ads_count_per_break": "2",
                "ads_interval_min": "12",
                "ads_probability": "40",
                "ads_cooldown_min": "5",
                "ads_cooldown_videos": "1",
                "ads_shuffle_bag": "1",
                "ads_skip_short_videos_enabled": "1",
                "ads_short_video_max_sec": "90",
                "ads_volume_adjust_enabled": "1",
                "ads_volume_delta_pct": "-15",
                "ads_schedule_enabled": "1",
                "ads_schedule_start": "18:00",
                "ads_schedule_end": "02:30",
            },
            follow_redirects=False,
        )
        assert save.status_code == 303
        assert save.headers["location"] == "/ads?saved=1"

        settings = app.state.db.get_settings()
        assert settings["ads_mode"] == "interval_min"
        assert settings["ads_interval_min"] == "12"
        assert settings["ads_volume_delta_pct"] == "-15"

        # Toggle y prioridad
        assert client.post(f"/ads/{ad.id}/toggle").status_code == 200
        assert app.state.db.get_media_by_id(ad.id).active is False

        assert client.post(f"/ads/{ad.id}/priority?priority=3").status_code == 200
        assert app.state.db.get_media_by_id(ad.id).ad_priority == 3

        assert client.post(f"/ads/{ad.id}/priority?priority=9").status_code == 422


def test_resume_persisted_queue_after_restart_and_play_queue_item(tmp_path: Path) -> None:
    from app.database import Database

    db_path = tmp_path / "barcast.db"
    db = Database(db_path)
    db.init_schema()
    db.set_settings({"ads_enabled": "0", "server_advertise_host": "127.0.0.1"})

    def _seed(name: str):
        return db.upsert_media(
            title=name,
            filepath=str(tmp_path / f"{name}.mp4"),
            stage="cast",
            media_type="video",
            file_size=100,
            file_mtime=1.0,
            duration_sec=120.0,
            width=1280,
            height=720,
            video_codec="h264",
            pix_fmt="yuv420p",
            audio_codec="aac",
            faststart=True,
            format_status="ready",
        )

    v1, v2, v3 = _seed("Uno"), _seed("Dos"), _seed("Tres")
    q1, q2, q3 = db.replace_queue_from_media_ids([v1.id, v2.id, v3.id])
    db.update_player_state(current_queue_item_id=q2.id, current_media_id=v2.id)

    app = create_app(db_path=db_path, scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        desktop = client.get("/")
        assert desktop.status_code == 200
        assert f"/queue/{q2.id}/play" in desktop.text

        mobile = client.get("/m")
        assert mobile.status_code == 200
        assert f"/m/queue/{q2.id}/play" in mobile.text

        resumed = client.post("/player/toggle-pause")
        assert resumed.status_code == 200
        assert app.state.chromecast.get_media_status().player_state == "PLAYING"
        assert app.state.db.get_player_state().current_queue_item_id == q2.id

        assert client.post("/player/stop").status_code == 200
        resumed_m = client.post("/m/player/toggle-pause")
        assert resumed_m.status_code == 200
        assert app.state.chromecast.get_media_status().player_state == "PLAYING"
        assert app.state.db.get_player_state().current_queue_item_id == q2.id

        assert client.post(f"/queue/{q3.id}/play").status_code == 200
        assert app.state.db.get_player_state().current_queue_item_id == q3.id

        assert client.post(f"/m/queue/{q1.id}/play").status_code == 200
        assert app.state.db.get_player_state().current_queue_item_id == q1.id

        assert client.post("/queue/9999/play").status_code == 404
