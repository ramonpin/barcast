"""Tests de sincronización SSE cruzada entre escritorio (`/`) y móvil (`/m`)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def _seed(app, tmp_path: Path, name: str, *, media_type: str = "video"):
    return app.state.db.upsert_media(
        title=name,
        filepath=str(tmp_path / f"{name}.mp4"),
        stage="cast",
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
        format_status="ready",
    )


def test_mobile_sse_stream_initial_payload(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        with client.stream("GET", "/m/events?view=player") as stream:
            assert stream.status_code == 200
            assert "text/event-stream" in stream.headers["content-type"]
            collected = ""
            for line in stream.iter_lines():
                collected += line + "\n"
                if "datastar-patch-signals" in collected:
                    break
            assert "mobile-cast-status" in collected
            assert "datastar-patch-signals" in collected


def test_bidirectional_sync_between_desktop_and_mobile(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        video = _seed(app, tmp_path, "Sync Track")
        ad = _seed(app, tmp_path, "Sync Ad", media_type="ad")

        bus = app.state.event_bus
        d_panel = bus.subscribe("desktop", "panel")
        d_ads = bus.subscribe("desktop", "ads")
        m_player = bus.subscribe("mobile", "player")
        m_ads = bus.subscribe("mobile", "ads")

        # 1. Acción desde móvil (/m) difunde a escritorio y móvil
        assert client.post(f"/m/player/play/{video.id}").status_code == 200
        assert d_panel.queue.qsize() >= 1
        assert m_player.queue.qsize() >= 1

        while not d_panel.queue.empty():
            d_panel.queue.get_nowait()
        while not m_player.queue.empty():
            m_player.queue.get_nowait()

        assert client.post("/m/player/volume", params={"level": 35}).status_code == 200
        assert d_panel.queue.qsize() >= 1
        assert m_player.queue.qsize() >= 1

        # 2. Toggle anuncio desde móvil actualiza pool en escritorio y móvil
        assert client.post(f"/m/ads/{ad.id}/toggle").status_code == 200
        assert d_ads.queue.qsize() >= 1
        assert m_ads.queue.qsize() >= 1

        while not m_player.queue.empty():
            m_player.queue.get_nowait()
        while not m_ads.queue.empty():
            m_ads.queue.get_nowait()

        # 3. Acciones desde escritorio (/) difunden a móvil
        assert client.post("/player/toggle-pause").status_code == 200
        assert m_player.queue.qsize() >= 1

        assert client.post(f"/ads/{ad.id}/toggle").status_code == 200
        assert m_ads.queue.qsize() >= 1
