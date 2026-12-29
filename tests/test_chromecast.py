"""Tests de autodetección IP LAN y `MockChromecastController`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pychromecast.controllers.media import MediaStatus
from pychromecast.controllers.receiver import CastStatus
from pychromecast.error import RequestFailed

from app import chromecast
from app.chromecast import (
    BARCAST_CONTROL_NAMESPACE,
    DEFAULT_CAST_APP_ID,
    DEFAULT_PRELOAD_TIME_SEC,
    CastQueueItem,
    ConnectionState,
    MediaPlaybackStatus,
    MockChromecastController,
    PyChromecastController,
    _build_queue_item_payload,
    _QueueStateObserver,
    build_mobile_url,
    build_receiver_url,
    detect_local_ip,
    extract_slot_id,
    normalize_cast_app_id,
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


def test_pychromecast_media_status_does_not_reset_receiver_volume() -> None:
    ctrl = PyChromecastController()
    ctrl.handle_cast_status(
        CastStatus(
            is_active_input=True,
            is_stand_by=False,
            volume_level=0.35,
            volume_muted=True,
            app_id="CC1AD845",
            display_name="Default Media Receiver",
            namespaces=[],
            session_id="s1",
            transport_id="t1",
            status_text="Ready",
            icon_url=None,
            volume_control_type="attenuation",
        )
    )
    assert ctrl.get_media_status().volume_level == 0.35
    assert ctrl.get_media_status().volume_muted is True

    # El receptor Chromecast reporta 1.0 en MediaStatus al cambiar de vídeo o pausar.
    incoming = MediaStatus()
    incoming.player_state = "PLAYING"
    incoming.media_session_id = 2
    incoming.volume_level = 1.0
    incoming.volume_muted = False
    ctrl.handle_media_status(incoming)

    assert ctrl.get_media_status().player_state == "PLAYING"
    assert ctrl.get_media_status().volume_level == 0.35
    assert ctrl.get_media_status().volume_muted is True


async def test_pychromecast_controls_idempotent_without_session_or_connection() -> None:
    ctrl = PyChromecastController()
    # Sin conexión no lanza errores 500
    await ctrl.stop()
    await ctrl.pause()
    await ctrl.play()
    await ctrl.seek(10.0)
    assert await ctrl.set_volume(0.5) == 0.75
    assert await ctrl.set_volume_muted(True) is False
    assert ctrl.get_media_status().player_state == "IDLE"
    assert ctrl.get_media_status().idle_reason == "CANCELLED"

    # Con Chromecast conectado pero sin sesión multimedia activa
    called = False

    def _fail_stop() -> None:
        nonlocal called
        called = True
        raise RequestFailed("Failed to execute stop.")

    ctrl._cast = cast(
        Any,
        SimpleNamespace(
            media_controller=SimpleNamespace(
                is_active=False,
                status=SimpleNamespace(media_session_id=None),
                stop=_fail_stop,
            )
        ),
    )
    await ctrl.stop()
    assert called is False
    assert ctrl.get_media_status().player_state == "IDLE"
    assert ctrl.get_media_status().idle_reason == "CANCELLED"

    # Incluso si pychromecast lanza RequestFailed en sesión activa, stop() es idempotente
    ctrl._cast = cast(
        Any,
        SimpleNamespace(
            media_controller=SimpleNamespace(
                is_active=True,
                status=SimpleNamespace(media_session_id=1),
                stop=_fail_stop,
            )
        ),
    )
    await ctrl.stop()
    assert called is True
    assert ctrl.get_media_status().player_state == "IDLE"
    assert ctrl.get_media_status().idle_reason == "CANCELLED"


async def test_queue_payload_and_play_media_omit_title_thumb_and_metadata() -> None:
    item = CastQueueItem(
        url="http://192.168.1.10:8000/stream/7?slot=42",
        slot_id=42,
        duration=95.0,
    )
    payload = _build_queue_item_payload(item)
    assert payload["preloadTime"] == DEFAULT_PRELOAD_TIME_SEC
    assert payload["autoplay"] is True
    assert payload["customData"] == {"barcast_slot": 42}
    assert "metadata" not in payload["media"]
    assert "title" not in payload["media"]
    assert "thumb" not in payload["media"]
    assert payload["media"]["customData"] == {"barcast_slot": 42}
    assert extract_slot_id(payload["media"]["customData"], payload["media"]["contentId"]) == 42
    assert extract_slot_id(None, "http://192.168.1.10:8000/stream/7?slot=99") == 99

    recorded: dict[str, Any] = {}

    def _fake_play_media(url: str, content_type: str, **kwargs: Any) -> None:
        recorded["url"] = url
        recorded["content_type"] = content_type
        recorded["kwargs"] = kwargs

    ctrl = PyChromecastController()
    ctrl._cast = cast(
        Any,
        SimpleNamespace(
            media_controller=SimpleNamespace(
                play_media=_fake_play_media,
                block_until_active=lambda timeout=10.0: None,
            )
        ),
    )
    await ctrl.play_media(
        "http://192.168.1.10:8000/stream/7",
        title="No debe enviarse",
        thumb="http://192.168.1.10:8000/thumbs/7",
    )
    assert recorded["content_type"] == "video/mp4"
    assert "title" not in recorded["kwargs"]
    assert "thumb" not in recorded["kwargs"]


def test_queue_state_observer_tracks_items_and_active_slot() -> None:
    ctrl = PyChromecastController()
    observer = _QueueStateObserver(ctrl)
    events: list[MediaPlaybackStatus] = []
    ctrl.add_media_listener(events.append)

    raw_status = {
        "type": "MEDIA_STATUS",
        "status": [
            {
                "mediaSessionId": 5,
                "playerState": "PLAYING",
                "currentItemId": 102,
                "media": {
                    "contentId": "http://192.168.1.10:8000/stream/9?slot=2",
                    "customData": {"barcast_slot": 2},
                },
                "items": [
                    {
                        "itemId": 101,
                        "customData": {"barcast_slot": 1},
                        "media": {"contentId": "http://192.168.1.10:8000/stream/1?slot=1"},
                    },
                    {
                        "itemId": 102,
                        "customData": {"barcast_slot": 2},
                        "media": {"contentId": "http://192.168.1.10:8000/stream/9?slot=2"},
                    },
                ],
            }
        ],
    }
    assert observer.receive_message(None, raw_status) is True
    assert ctrl.get_queued_item_ids() == {1: 101, 2: 102}
    assert ctrl.get_media_status().current_item_id == 102
    assert ctrl.get_media_status().active_slot_id == 2
    assert len(events) == 1
    assert observer.receive_message(None, {"type": "PING"}) is False


async def test_mock_chromecast_native_queue_advances_without_idle() -> None:
    now = 50.0
    cast_ctrl = MockChromecastController(clock=lambda: now)
    events: list[MediaPlaybackStatus] = []
    cast_ctrl.add_media_listener(events.append)
    await cast_ctrl.connect()

    item1 = CastQueueItem(url="http://127.0.0.1:8000/stream/1?slot=1", slot_id=1, duration=10.0)
    item2 = CastQueueItem(url="http://127.0.0.1:8000/stream/2?slot=2", slot_id=2, duration=20.0)
    item3 = CastQueueItem(url="http://127.0.0.1:8000/stream/3?slot=3", slot_id=3, duration=15.0)

    await cast_ctrl.load_queue([item1, item2])
    sid = cast_ctrl.get_media_status().media_session_id
    assert cast_ctrl.get_media_status().active_slot_id == 1
    assert cast_ctrl.get_media_status().title is None

    old_cid = cast_ctrl.get_queued_item_ids()[2]
    await cast_ctrl.queue_remove([old_cid])
    new_cid = await cast_ctrl.queue_insert(item3)
    assert new_cid is not None
    assert 2 not in cast_ctrl.get_queued_item_ids()
    assert cast_ctrl.get_queued_item_ids()[3] == new_cid

    # Al terminar item1 pasa directo a item3 manteniendo media_session_id y PLAYING
    now += 11.0
    status = cast_ctrl.get_media_status()
    assert status.player_state == "PLAYING"
    assert status.media_session_id == sid
    assert status.active_slot_id == 3

    # Al terminar el último ítem sí pasa a IDLE / FINISHED
    now += 20.0
    end_status = cast_ctrl.get_media_status()
    assert end_status.player_state == "IDLE"
    assert end_status.idle_reason == "FINISHED"
    assert [e.player_state for e in events].count("IDLE") == 1


def test_observer_handles_intermediate_idle_with_loading_item_atomically() -> None:
    ctrl = PyChromecastController()
    observer = _QueueStateObserver(ctrl)
    events: list[MediaPlaybackStatus] = []
    ctrl.add_media_listener(events.append)

    initial = {
        "type": "MEDIA_STATUS",
        "status": [
            {
                "mediaSessionId": 10,
                "playerState": "PLAYING",
                "currentItemId": 101,
                "media": {
                    "contentId": "http://192.168.1.10:8000/stream/3?slot=1",
                    "customData": {"barcast_slot": 1},
                    "duration": 252.0,
                },
                "items": [
                    {
                        "itemId": 101,
                        "customData": {"barcast_slot": 1},
                        "media": {"contentId": "http://192.168.1.10:8000/stream/3?slot=1"},
                    },
                    {
                        "itemId": 102,
                        "customData": {"barcast_slot": 2},
                        "media": {"contentId": "http://192.168.1.10:8000/stream/6?slot=2"},
                    },
                ],
            }
        ],
    }
    assert observer.receive_message(None, initial) is True

    # Transición intermedia real de Chromecast: IDLE/FINISHED mientras carga el ítem 102.
    transition = {
        "type": "MEDIA_STATUS",
        "status": [
            {
                "mediaSessionId": 10,
                "playerState": "IDLE",
                "idleReason": "FINISHED",
                "loadingItemId": 102,
                "extendedStatus": {
                    "playerState": "LOADING",
                    "media": {"contentId": "http://192.168.1.10:8000/stream/6?slot=2"},
                },
            }
        ],
    }
    assert observer.receive_message(None, transition) is True
    mid = ctrl.get_media_status()
    assert mid.player_state == "IDLE"
    assert mid.idle_reason == "FINISHED"
    assert mid.loading_item_id == 102
    assert mid.active_slot_id == 1
    assert ctrl.get_queued_item_ids() == {1: 101, 2: 102}

    playing_next = {
        "type": "MEDIA_STATUS",
        "status": [
            {
                "mediaSessionId": 10,
                "playerState": "PLAYING",
                "currentItemId": 102,
                "media": {
                    "contentId": "http://192.168.1.10:8000/stream/6?slot=2",
                    "customData": {"barcast_slot": 2},
                    "duration": 10.0,
                },
            }
        ],
    }
    assert observer.receive_message(None, playing_next) is True
    after = ctrl.get_media_status()
    assert after.player_state == "PLAYING"
    assert after.idle_reason is None
    assert after.loading_item_id is None
    assert after.active_slot_id == 2
    assert len(events) == 3


def test_normalize_cast_app_id_and_receiver_url(monkeypatch) -> None:
    assert normalize_cast_app_id("") == ""
    assert normalize_cast_app_id("   ") == ""
    assert normalize_cast_app_id(None) == ""
    assert normalize_cast_app_id("a1b2c3d4") == "A1B2C3D4"
    with pytest.raises(ValueError):
        normalize_cast_app_id("invalid")
    with pytest.raises(ValueError):
        normalize_cast_app_id("1234567")

    monkeypatch.setattr(chromecast, "_udp_probe_ip", lambda host, port: "192.168.1.44")
    url = build_receiver_url({"chromecast_ip": "127.0.0.1", "server_port": "8090"})
    assert url == "http://192.168.1.44:8090/receiver"


async def test_custom_receiver_uses_software_volume_and_switches_back() -> None:
    ctrl = PyChromecastController()
    sent_messages: list[tuple[str, dict[str, Any]]] = []
    hw_calls: list[tuple[str, Any]] = []

    media_controller = SimpleNamespace(
        supporting_app_id=DEFAULT_CAST_APP_ID,
        app_must_match=False,
    )
    receiver_controller = SimpleNamespace(
        set_volume=lambda lvl: hw_calls.append(("set_volume", lvl)) or lvl,
        set_volume_muted=lambda flag: hw_calls.append(("set_volume_muted", flag)),
    )
    ctrl._cast = cast(
        Any,
        SimpleNamespace(
            media_controller=media_controller,
            socket_client=SimpleNamespace(receiver_controller=receiver_controller),
        ),
    )
    ctrl._control_controller.registered(
        cast(
            Any,
            SimpleNamespace(
                app_namespaces=[BARCAST_CONTROL_NAMESPACE],
                send_app_message=lambda ns, data, **kwargs: sent_messages.append((ns, data)),
                send_platform_message=lambda ns, data, **kwargs: None,
            ),
        )
    )

    ctrl.set_app_id("deadbeef")
    assert ctrl.uses_custom_receiver is True
    assert ctrl.get_app_id() == "DEADBEEF"
    assert media_controller.supporting_app_id == "DEADBEEF"
    assert media_controller.app_must_match is True

    assert await ctrl.set_volume(0.42) == 0.42
    assert await ctrl.set_volume_muted(True) is True
    assert hw_calls == []
    assert sent_messages[0] == (
        BARCAST_CONTROL_NAMESPACE,
        {"type": "SET_VOLUME", "level": 0.42, "muted": False},
    )
    assert sent_messages[1] == (
        BARCAST_CONTROL_NAMESPACE,
        {"type": "SET_VOLUME", "level": 0.42, "muted": True},
    )

    # El volumen físico del Chromecast no pisa el volumen software del receptor.
    ctrl.handle_cast_status(
        CastStatus(
            is_active_input=True,
            is_stand_by=False,
            volume_level=0.99,
            volume_muted=False,
            app_id="DEADBEEF",
            display_name="BarCast",
            namespaces=[],
            session_id="s1",
            transport_id="t1",
            status_text="",
            icon_url=None,
            volume_control_type="attenuation",
        )
    )
    assert ctrl.get_media_status().volume_level == 0.42
    assert ctrl.get_media_status().volume_muted is True

    # Al vaciar el app_id vuelve al Default Media Receiver y volumen hardware.
    ctrl.set_app_id("")
    assert ctrl.uses_custom_receiver is False
    assert ctrl.get_app_id() == DEFAULT_CAST_APP_ID
    assert media_controller.supporting_app_id == DEFAULT_CAST_APP_ID
    assert media_controller.app_must_match is False
    assert await ctrl.set_volume(0.6) == 0.6
    assert hw_calls == [("set_volume", 0.6)]
