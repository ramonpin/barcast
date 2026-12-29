"""Tests de autodetección IP LAN y `MockChromecastController`."""

from __future__ import annotations

from app import chromecast
from app.chromecast import (
    ConnectionState,
    MediaPlaybackStatus,
    MockChromecastController,
    build_mobile_url,
    detect_local_ip,
    resolve_advertise_host,
)


def test_resolve_advertise_host_override_and_udp_fallback() -> None:
    assert resolve_advertise_host({"server_advertise_host": "10.0.0.5"}) == "10.0.0.5"
    assert build_mobile_url({"server_advertise_host": "10.0.0.5", "server_port": "9000"}) == (
        "http://10.0.0.5:9000/m"
    )
    detected = resolve_advertise_host({"server_advertise_host": "", "chromecast_ip": ""})
    assert len(detected.split(".")) == 4


def test_mobile_url_never_uses_loopback_when_lan_available(monkeypatch) -> None:
    monkeypatch.setattr(chromecast, "_udp_probe_ip", lambda host, port: "192.168.1.44")

    assert detect_local_ip("127.0.0.1") == "192.168.1.44"
    url = build_mobile_url(
        {
            "chromecast_ip": "127.0.0.1",
            "server_advertise_host": "localhost",
            "server_port": "8000",
        }
    )
    assert url == "http://192.168.1.44:8000/m"
    assert "localhost" not in url
    assert "127.0.0.1" not in url

    manual = build_mobile_url({"server_advertise_host": "192.168.1.77", "server_port": "8000"})
    assert manual == "http://192.168.1.77:8000/m"


async def test_mock_chromecast_playback_volume_and_listeners() -> None:
    now = 100.0
    cast = MockChromecastController(clock=lambda: now)

    media_events: list[MediaPlaybackStatus] = []
    conn_events: list[ConnectionState] = []
    cast.add_media_listener(media_events.append)
    cast.add_connection_listener(conn_events.append)

    devices = await cast.discover()
    assert len(devices) == 1

    connected = await cast.connect(name=devices[0].name)
    assert connected.host == devices[0].host
    assert conn_events[-1].status == "CONNECTED"

    await cast.play_media("http://127.0.0.1:8000/stream/1", title="Track 1", duration=60.0)
    s1 = cast.get_media_status()
    assert s1.player_state == "PLAYING"
    assert s1.media_session_id == 1

    now += 20.0
    await cast.pause()
    assert cast.get_media_status().player_state == "PAUSED"
    assert cast.get_media_status().current_time == 20.0

    await cast.play()
    await cast.seek(50.0)
    assert cast.get_media_status().current_time == 50.0

    # Avanzar hasta finalizar -> IDLE / FINISHED
    now += 15.0
    finished = cast.get_media_status()
    assert finished.player_state == "IDLE"
    assert finished.idle_reason == "FINISHED"

    # Volumen con clamp y mute
    assert await cast.set_volume(1.5) == 1.0
    assert await cast.set_volume(-0.2) == 0.0
    assert await cast.set_volume(0.65) == 0.65
    assert await cast.set_volume_muted(True) is True
    assert cast.get_media_status().volume_muted is True

    # Nuevo play incrementa media_session_id; stop pasa a CANCELLED
    await cast.play_media("http://127.0.0.1:8000/stream/2", title="Track 2", duration=30.0)
    assert cast.get_media_status().media_session_id == 2
    await cast.stop()
    assert cast.get_media_status().player_state == "IDLE"
    assert cast.get_media_status().idle_reason == "CANCELLED"
    assert len(media_events) >= 6
