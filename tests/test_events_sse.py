"""Tests del bus SSE (`app.events`) e integración de rutas de control en Fase 2."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.events import EventBus
from app.main import create_app


def test_event_bus_view_isolation_and_bounds() -> None:
    bus = EventBus()
    # Sin suscriptores es no-op
    assert bus.publish_signals({"progressPct": 10}, views={"panel"}) == 0

    desktop_panel = bus.subscribe("desktop", "panel", maxsize=2)
    desktop_lib = bus.subscribe("desktop", "library", maxsize=2)
    mobile_panel = bus.subscribe("mobile", "panel", maxsize=2)

    assert bus.publish_signals({"progressPct": 25}, views={"panel"}) == 2
    assert desktop_panel.queue.qsize() == 1
    assert mobile_panel.queue.qsize() == 1
    assert desktop_lib.queue.qsize() == 0

    assert bus.publish_elements('<div id="x">1</div>', channels={"desktop"}, views={"library"}) == 1
    assert desktop_lib.queue.qsize() == 1

    # Cola acotada descarta el más antiguo sin bloquear
    bus.publish_signals({"n": 1}, channels={"desktop"}, views={"panel"})
    bus.publish_signals({"n": 2}, channels={"desktop"}, views={"panel"})
    assert desktop_panel.queue.qsize() == 2

    bus.unsubscribe(mobile_panel)
    assert bus.subscriber_count(view="panel") == 1


def test_player_controls_mock_cast_and_sse_stream(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        db = app.state.db
        media_root = tmp_path / "media"
        cast_dir = media_root / "videos" / "cast"
        raw_dir = media_root / "videos" / "raw"
        cast_dir.mkdir(parents=True, exist_ok=True)
        raw_dir.mkdir(parents=True, exist_ok=True)
        db.set_settings(
            {
                "videos_cast_folder": str(cast_dir),
                "videos_raw_folder": str(raw_dir),
                "server_advertise_host": "127.0.0.1",
                "server_port": "8000",
            }
        )

        cast_file = cast_dir / "tema.mp4"
        cast_file.write_bytes(b"mp4")
        raw_file = raw_dir / "crudo.mkv"
        raw_file.write_bytes(b"mkv")

        cast_media = db.upsert_media(
            title="Tema En Vivo",
            filepath=str(cast_file.resolve()),
            stage="cast",
            media_type="video",
            file_size=3,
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
        raw_media = db.upsert_media(
            title="Crudo",
            filepath=str(raw_file.resolve()),
            stage="raw",
            media_type="video",
            file_size=3,
            file_mtime=1.0,
            duration_sec=60.0,
            width=1280,
            height=720,
            video_codec="hevc",
            pix_fmt="yuv420p",
            audio_codec="ac3",
            faststart=False,
            format_status="needs_conversion",
        )

        disc = client.post("/settings/chromecast/discover")
        assert disc.status_code == 200
        assert "Sala Principal (Simulado)" in disc.text

        conn = client.post(
            "/settings/chromecast/connect",
            params={"name": "Sala Principal (Simulado)", "host": "127.0.0.1"},
        )
        assert conn.status_code == 200
        assert "Conectado a Sala Principal (Simulado)" in conn.text

        # Bloqueo estricto de archivos raw/
        assert client.post(f"/player/play/{raw_media.id}").status_code == 403

        play = client.post(f"/player/play/{cast_media.id}")
        assert play.status_code == 200
        assert "datastar-patch-signals" in play.text
        assert "Tema En Vivo" in play.text

        pause = client.post("/player/toggle-pause")
        assert pause.status_code == 200
        assert "PAUSED" in pause.text

        vol = client.post("/player/volume", params={"level": 45})
        assert vol.status_code == 200
        assert '"volumePct":45' in vol.text.replace(" ", "")

        mute = client.post("/player/mute")
        assert mute.status_code == 200
        assert '"muted":true' in mute.text.replace(" ", "")

        stop = client.post("/player/stop")
        assert stop.status_code == 200
        assert "IDLE" in stop.text

        # Verifica entrega inicial en el stream SSE sin colgarse
        with client.stream("GET", "/events?view=panel") as stream:
            assert stream.status_code == 200
            assert "text/event-stream" in stream.headers["content-type"]
            seen = ""
            for line in stream.iter_lines():
                seen += line + "\n"
                if "datastar-patch-signals" in seen:
                    break
            assert "datastar-patch-elements" in seen
            assert "datastar-patch-signals" in seen
