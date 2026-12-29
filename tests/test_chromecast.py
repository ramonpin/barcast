"""Tests de autodetección IP LAN y `MockChromecastController`."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from fastapi.testclient import TestClient
from pychromecast.controllers.media import MediaStatus
from pychromecast.controllers.receiver import CastStatus
from pychromecast.error import RequestFailed

from app import chromecast
from app.chromecast import (
    DEFAULT_PRELOAD_TIME_SEC,
    CastDeviceInfo,
    CastQueueItem,
    ConnectionState,
    MediaPlaybackStatus,
    MockChromecastController,
    PyChromecastController,
    _build_queue_item_payload,
    _QueueStateObserver,
    build_mobile_url,
    detect_local_ip,
    extract_slot_id,
    resolve_advertise_host,
)
from app.database import Database
from app.events import EventBus
from app.main import create_app
from app.player import PlayerEngine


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


def _fake_pychromecast(name: str, host: str) -> Any:
    return SimpleNamespace(
        name=name,
        model_name="Chromecast",
        uuid=f"uuid-{host}",
        cast_info=SimpleNamespace(friendly_name=name, host=host, port=8009),
        wait=lambda timeout=10.0: None,
    )


def test_pychromecast_connect_sync_host_only_and_named(monkeypatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    browser = SimpleNamespace(stop_discovery=lambda: None)
    other = _fake_pychromecast("Cocina", "192.168.1.40")
    target = _fake_pychromecast("Barra", "192.168.1.50")

    def _fake_get_chromecasts(**kwargs: Any) -> tuple[list[Any], Any]:
        calls.append(("get_chromecasts", kwargs))
        return [other, target], browser

    def _fake_get_listed(**kwargs: Any) -> tuple[list[Any], Any]:
        calls.append(("get_listed_chromecasts", kwargs))
        return [target], browser

    monkeypatch.setattr(chromecast.pychromecast, "get_chromecasts", _fake_get_chromecasts)
    monkeypatch.setattr(chromecast.pychromecast, "get_listed_chromecasts", _fake_get_listed)

    ctrl = PyChromecastController()
    _, _, host_info = ctrl._connect_sync(name=None, host="192.168.1.50")
    assert host_info.name == "Barra"
    assert host_info.host == "192.168.1.50"
    assert calls[0] == ("get_chromecasts", {"timeout": 5.0, "known_hosts": ["192.168.1.50"]})

    _, _, named_info = ctrl._connect_sync(name="Barra", host="192.168.1.50")
    assert named_info.name == "Barra"
    assert calls[1] == (
        "get_listed_chromecasts",
        {
            "friendly_names": ["Barra"],
            "known_hosts": ["192.168.1.50"],
            "discovery_timeout": 5.0,
        },
    )


def test_last_chromecast_persists_across_app_restarts(tmp_path: Path) -> None:
    db_path = tmp_path / "barcast.db"

    app1 = create_app(db_path=db_path, scan_on_startup=False, use_mock_cast=True)
    with TestClient(app1) as client1:
        conn = client1.post(
            "/settings/chromecast/connect",
            params={"name": "Barra TV", "host": "192.168.1.55"},
        )
        assert conn.status_code == 200
        assert "Conectado a Barra TV" in conn.text

    app2 = create_app(db_path=db_path, scan_on_startup=False, use_mock_cast=True)
    with TestClient(app2) as client2:
        desktop_panel = client2.get("/")
        assert desktop_panel.status_code == 200
        assert "Chromecast: Barra TV" in desktop_panel.text

        mobile_page = client2.get("/m")
        assert mobile_page.status_code == 200
        assert "Barra TV" in mobile_page.text

        settings_page = client2.get("/settings")
        assert settings_page.status_code == 200
        assert "Conectado a Barra TV (192.168.1.55)" in settings_page.text


def test_startup_reconnect_updates_dhcp_ip(tmp_path: Path) -> None:
    db_path = tmp_path / "barcast.db"
    db = Database(db_path)
    db.init_schema()
    db.set_settings({"chromecast_name": "Barra TV", "chromecast_ip": "192.168.1.55"})

    mock = MockChromecastController(
        devices=[
            CastDeviceInfo(
                name="Barra TV",
                host="192.168.1.99",
                model_name="Mock Chromecast",
            )
        ]
    )
    app = create_app(db_path=db_path, scan_on_startup=False, chromecast_backend=mock)
    with TestClient(app) as client:
        resp = client.get("/settings")
        assert resp.status_code == 200
        assert "Conectado a Barra TV (192.168.1.99)" in resp.text
        assert mock.get_connection_state().host == "192.168.1.99"
        assert app.state.db.get_settings()["chromecast_ip"] == "192.168.1.99"


class _FailingMockCast(MockChromecastController):
    async def connect(
        self,
        name: str | None = None,
        host: str | None = None,
    ) -> CastDeviceInfo:
        _ = name, host
        raise RuntimeError("No se encontró el Chromecast solicitado en la red local.")


def test_unreachable_saved_chromecast_shows_reconnect_and_disconnect_preserves(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "barcast.db"
    db = Database(db_path)
    db.init_schema()
    db.set_settings({"chromecast_name": "Dormitorio", "chromecast_ip": "192.168.1.101"})

    app_fail = create_app(
        db_path=db_path,
        scan_on_startup=False,
        chromecast_backend=_FailingMockCast(),
    )
    with TestClient(app_fail) as client:
        desktop_settings = client.get("/settings")
        assert desktop_settings.status_code == 200
        assert app_fail.state.chromecast.get_connection_state().status == "DISCONNECTED"
        assert "Dormitorio" in desktop_settings.text
        assert "Reconectar" in desktop_settings.text

        mobile_settings = client.get("/m/settings")
        assert mobile_settings.status_code == 200
        assert "Dormitorio" in mobile_settings.text
        assert "Reconectar" in mobile_settings.text

        disc_empty = client.post("/settings/chromecast/disconnect")
        assert disc_empty.status_code == 200
        assert "Reconectar" in disc_empty.text
        assert app_fail.state.db.get_settings()["chromecast_name"] == "Dormitorio"
        assert app_fail.state.db.get_settings()["chromecast_ip"] == "192.168.1.101"

    app_ok = create_app(db_path=db_path, scan_on_startup=False, use_mock_cast=True)
    with TestClient(app_ok) as client:
        assert client.get("/").status_code == 200
        disc = client.post("/settings/chromecast/disconnect")
        assert disc.status_code == 200
        assert app_ok.state.chromecast.get_connection_state().status == "DISCONNECTED"
        assert "Dormitorio" in disc.text
        assert "Conectar" in disc.text
        saved = app_ok.state.db.get_settings()
        assert saved["chromecast_name"] == "Dormitorio"
        assert saved["chromecast_ip"] == "192.168.1.101"


class _DelayedMockCast(MockChromecastController):
    def __init__(self, gate: asyncio.Event) -> None:
        super().__init__()
        self._gate = gate
        self.connect_calls = 0

    async def connect(
        self,
        name: str | None = None,
        host: str | None = None,
    ) -> CastDeviceInfo:
        self.connect_calls += 1
        await self._gate.wait()
        return await super().connect(name=name, host=host)


async def test_ensure_connected_awaits_in_flight_startup_reconnect(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings({"chromecast_name": "Barra TV", "chromecast_ip": "192.168.1.55"})

    gate = asyncio.Event()
    mock = _DelayedMockCast(gate)
    engine = PlayerEngine(db=db, chromecast=mock, event_bus=EventBus())

    task = engine.start_saved_reconnect()
    assert task is not None
    await asyncio.sleep(0)

    ensure_task = asyncio.create_task(engine._ensure_connected())
    await asyncio.sleep(0)
    assert mock.connect_calls == 1
    assert not ensure_task.done()

    gate.set()
    await ensure_task
    assert await task is True
    assert mock.connect_calls == 1
    assert mock.get_connection_state().status == "CONNECTED"
