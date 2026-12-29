"""Abstracción de Chromecast (`pychromecast` real en hilo serializado + simulador)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol

import pychromecast
from pychromecast.controllers.media import MediaStatus, MediaStatusListener
from pychromecast.controllers.receiver import CastStatus, CastStatusListener
from pychromecast.error import PyChromecastError
from pychromecast.socket_client import ConnectionStatus, ConnectionStatusListener

logger = logging.getLogger(__name__)


@dataclass(slots=True, frozen=True)
class CastDeviceInfo:
    """Información pública de un dispositivo Chromecast descubierto."""

    name: str
    host: str
    port: int = 8009
    model_name: str = "Chromecast"
    uuid: str = ""


@dataclass(slots=True, frozen=True)
class MediaPlaybackStatus:
    """Snapshot inmutable del estado multimedia del Chromecast."""

    player_state: str = "IDLE"
    idle_reason: str | None = None
    media_session_id: int | None = None
    content_id: str | None = None
    title: str | None = None
    current_time: float = 0.0
    duration: float = 0.0
    volume_level: float = 0.75
    volume_muted: bool = False


@dataclass(slots=True, frozen=True)
class ConnectionState:
    """Snapshot inmutable del estado de conexión con el Chromecast."""

    status: str = "DISCONNECTED"
    device_name: str = ""
    host: str = ""


MediaStatusCallback = Callable[[MediaPlaybackStatus], None]
ConnectionStatusCallback = Callable[[ConnectionState], None]


class ChromecastBackend(Protocol):
    """Interfaz común para driver real (`pychromecast`) y simulador."""

    is_mock: bool

    async def discover(self, timeout: float = 5.0) -> list[CastDeviceInfo]: ...
    async def connect(
        self,
        name: str | None = None,
        host: str | None = None,
    ) -> CastDeviceInfo: ...
    async def disconnect(self) -> None: ...
    async def play_media(
        self,
        url: str,
        *,
        title: str,
        thumb: str | None = None,
        duration: float | None = None,
    ) -> None: ...
    async def pause(self) -> None: ...
    async def play(self) -> None: ...
    async def stop(self) -> None: ...
    async def seek(self, position: float) -> None: ...
    async def set_volume(self, level: float) -> float: ...
    async def set_volume_muted(self, muted: bool) -> bool: ...
    def get_media_status(self) -> MediaPlaybackStatus: ...
    def get_connection_state(self) -> ConnectionState: ...
    def get_discovered_devices(self) -> list[CastDeviceInfo]: ...
    def add_media_listener(self, cb: MediaStatusCallback) -> None: ...
    def add_connection_listener(self, cb: ConnectionStatusCallback) -> None: ...


# ------------------------------------------------------------------
# Autodetección de IP local LAN y URLs anunciadas
# ------------------------------------------------------------------


def _is_loopback_host(host: str | None) -> bool:
    if not host:
        return True
    clean = host.strip().lower()
    if not clean or clean == "localhost":
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def _udp_probe_ip(host: str, port: int) -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((host, port))
            ip = str(sock.getsockname()[0])
    except OSError:
        return None
    return ip if not _is_loopback_host(ip) else None


def _fallback_interface_ip() -> str | None:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return None
    for info in infos:
        ip = str(info[4][0])
        if not _is_loopback_host(ip):
            return ip
    return None


def detect_local_ip(target_ip: str | None = None) -> str:
    """Descubre la IP LAN de salida hacia la red actual ignorando loopback."""
    probes: list[tuple[str, int]] = []
    if target_ip and not _is_loopback_host(target_ip):
        probes.append((target_ip.strip(), 8009))
    probes.extend([("10.255.255.255", 1), ("8.8.8.8", 80), ("192.168.1.1", 80)])

    for probe_host, probe_port in probes:
        ip = _udp_probe_ip(probe_host, probe_port)
        if ip is not None:
            return ip

    fallback = _fallback_interface_ip()
    return fallback if fallback is not None else "127.0.0.1"


def resolve_advertise_host(
    settings: Mapping[str, str],
    target_ip: str | None = None,
    *,
    allow_loopback: bool = False,
) -> str:
    """Prioriza `server_advertise_host` manual; evita loopback salvo que se permita."""
    manual = settings.get("server_advertise_host", "").strip()
    if manual and (allow_loopback or not _is_loopback_host(manual)):
        return manual
    fallback_target = target_ip or settings.get("chromecast_ip", "").strip() or None
    if fallback_target and _is_loopback_host(fallback_target):
        fallback_target = None
    return detect_local_ip(fallback_target)


def _resolve_port(settings: Mapping[str, str]) -> int:
    try:
        port = int(settings.get("server_port", "8000"))
        return port if 1 <= port <= 65535 else 8000
    except ValueError:
        return 8000


def build_server_base_url(
    settings: Mapping[str, str],
    target_ip: str | None = None,
) -> str:
    """Construye la URL base anunciada en la red local (ej. `http://192.168.1.10:8000`)."""
    host = resolve_advertise_host(settings, target_ip=target_ip, allow_loopback=True)
    port = _resolve_port(settings)
    return f"http://{host}:{port}"


def build_mobile_url(
    settings: Mapping[str, str],
    target_ip: str | None = None,
) -> str:
    """Construye la URL móvil del QR usando siempre la IP de red actual (no loopback)."""
    host = resolve_advertise_host(settings, target_ip=target_ip, allow_loopback=False)
    port = _resolve_port(settings)
    return f"http://{host}:{port}/m"


def _clamp_volume(level: float) -> float:
    return max(0.0, min(1.0, float(level)))


# ------------------------------------------------------------------
# Implementación simulada (BARCAST_MOCK_CAST=1)
# ------------------------------------------------------------------


class MockChromecastController:
    """Simulador en memoria para pruebas locales y CI sin Chromecast físico."""

    is_mock: bool = True

    def __init__(
        self,
        *,
        devices: list[CastDeviceInfo] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._clock: Callable[[], float] = clock or time.monotonic
        self._devices: list[CastDeviceInfo] = list(
            devices
            if devices is not None
            else [
                CastDeviceInfo(
                    name="Sala Principal (Simulado)",
                    host="127.0.0.1",
                    port=8009,
                    model_name="Mock Chromecast",
                    uuid="mock-barcast-001",
                )
            ]
        )
        self._connection = ConnectionState()
        self._status = MediaPlaybackStatus()
        self._session_counter = 0
        self._started_at: float | None = None
        self._base_position: float = 0.0
        self._media_listeners: list[MediaStatusCallback] = []
        self._conn_listeners: list[ConnectionStatusCallback] = []

    def add_media_listener(self, cb: MediaStatusCallback) -> None:
        self._media_listeners.append(cb)

    def add_connection_listener(self, cb: ConnectionStatusCallback) -> None:
        self._conn_listeners.append(cb)

    def _emit_media(self) -> None:
        snapshot = self._status
        for cb in tuple(self._media_listeners):
            cb(snapshot)

    def _emit_connection(self) -> None:
        snapshot = self._connection
        for cb in tuple(self._conn_listeners):
            cb(snapshot)

    def _advance_position(self) -> bool:
        """Actualiza `current_time` si está en `PLAYING`; devuelve True si finalizó."""
        if self._status.player_state != "PLAYING" or self._started_at is None:
            return False
        elapsed = max(0.0, self._clock() - self._started_at)
        pos = self._base_position + elapsed
        if self._status.duration > 0 and pos >= self._status.duration:
            self._started_at = None
            self._base_position = 0.0
            self._status = replace(
                self._status,
                player_state="IDLE",
                idle_reason="FINISHED",
                current_time=self._status.duration,
            )
            return True
        self._status = replace(self._status, current_time=pos)
        return False

    def _match_device(self, name: str | None, host: str | None) -> CastDeviceInfo:
        for dev in self._devices:
            if (name and dev.name == name) or (host and dev.host == host):
                return dev
        if name or host:
            dev = CastDeviceInfo(
                name=name or f"Mock ({host})",
                host=host or "127.0.0.1",
                model_name="Mock Chromecast",
            )
            self._devices.append(dev)
            return dev
        return self._devices[0]

    async def discover(self, timeout: float = 5.0) -> list[CastDeviceInfo]:
        _ = timeout
        return list(self._devices)

    async def connect(
        self,
        name: str | None = None,
        host: str | None = None,
    ) -> CastDeviceInfo:
        device = self._match_device(name, host)
        self._connection = ConnectionState(
            status="CONNECTED",
            device_name=device.name,
            host=device.host,
        )
        self._emit_connection()
        return device

    async def disconnect(self) -> None:
        self._started_at = None
        self._base_position = 0.0
        self._connection = ConnectionState(status="DISCONNECTED")
        self._status = replace(
            self._status,
            player_state="IDLE",
            idle_reason=None,
            current_time=0.0,
        )
        self._emit_connection()

    async def play_media(
        self,
        url: str,
        *,
        title: str,
        thumb: str | None = None,
        duration: float | None = None,
    ) -> None:
        _ = thumb
        self._session_counter += 1
        self._started_at = self._clock()
        self._base_position = 0.0
        self._status = replace(
            self._status,
            player_state="PLAYING",
            idle_reason=None,
            media_session_id=self._session_counter,
            content_id=url,
            title=title,
            current_time=0.0,
            duration=float(duration) if duration and duration > 0 else 120.0,
        )
        self._emit_media()

    async def pause(self) -> None:
        finished = self._advance_position()
        if finished:
            self._emit_media()
            return
        if self._status.player_state == "PLAYING":
            self._base_position = self._status.current_time
            self._started_at = None
            self._status = replace(self._status, player_state="PAUSED")
            self._emit_media()

    async def play(self) -> None:
        if self._status.player_state == "PAUSED":
            self._started_at = self._clock()
            self._status = replace(self._status, player_state="PLAYING", idle_reason=None)
            self._emit_media()

    async def stop(self) -> None:
        self._started_at = None
        self._base_position = 0.0
        self._status = replace(
            self._status,
            player_state="IDLE",
            idle_reason="CANCELLED",
            current_time=0.0,
        )
        self._emit_media()

    async def seek(self, position: float) -> None:
        upper = self._status.duration if self._status.duration > 0 else max(0.0, position)
        clamped = max(0.0, min(upper, float(position)))
        self._base_position = clamped
        if self._status.player_state == "PLAYING":
            self._started_at = self._clock()
        self._status = replace(self._status, current_time=clamped)
        self._emit_media()

    async def set_volume(self, level: float) -> float:
        clamped = round(_clamp_volume(level), 2)
        self._status = replace(self._status, volume_level=clamped)
        self._emit_media()
        return clamped

    async def set_volume_muted(self, muted: bool) -> bool:
        flag = bool(muted)
        self._status = replace(self._status, volume_muted=flag)
        self._emit_media()
        return flag

    def get_media_status(self) -> MediaPlaybackStatus:
        finished = self._advance_position()
        if finished:
            self._emit_media()
        return self._status

    def get_connection_state(self) -> ConnectionState:
        return self._connection

    def get_discovered_devices(self) -> list[CastDeviceInfo]:
        return list(self._devices)

    def simulate_idle(self, reason: str) -> None:
        """Fuerza una transición `IDLE` con el motivo dado (útil para tests FSM)."""
        self._started_at = None
        self._base_position = 0.0
        self._status = replace(self._status, player_state="IDLE", idle_reason=reason)
        self._emit_media()

    def simulate_connection(self, status: str) -> None:
        """Fuerza una transición de estado de conexión (útil para tests)."""
        self._connection = replace(self._connection, status=status)
        self._emit_connection()


# ------------------------------------------------------------------
# Implementación real con pychromecast (hilo serializado)
# ------------------------------------------------------------------


def _device_from_cast(cast: pychromecast.Chromecast) -> CastDeviceInfo:
    cast_info = cast.cast_info
    return CastDeviceInfo(
        name=cast.name or cast_info.friendly_name or cast_info.host,
        host=cast_info.host,
        port=cast_info.port or 8009,
        model_name=cast.model_name or "Chromecast",
        uuid=str(cast.uuid) if cast.uuid else "",
    )


def _has_active_media_session(cast: pychromecast.Chromecast) -> bool:
    mc = cast.media_controller
    return bool(mc.is_active and mc.status.media_session_id is not None)


def _snapshot_from_pychromecast(
    status: MediaStatus,
    previous: MediaPlaybackStatus,
) -> MediaPlaybackStatus:
    meta = status.media_metadata if isinstance(status.media_metadata, dict) else {}
    title = meta.get("title") or previous.title
    # El volumen real del dispositivo proviene de `CastStatus` (receiver_controller);
    # `MediaStatus.volume_level` es el volumen del stream (suele reportar 1.0).
    return MediaPlaybackStatus(
        player_state=status.player_state or "IDLE",
        idle_reason=status.idle_reason,
        media_session_id=status.media_session_id,
        content_id=status.content_id or previous.content_id,
        title=str(title) if title is not None else None,
        current_time=float(status.current_time or 0.0),
        duration=float(status.duration or 0.0),
        volume_level=previous.volume_level,
        volume_muted=previous.volume_muted,
    )


class _CastStatusListenerBridge(CastStatusListener):
    def __init__(self, owner: PyChromecastController) -> None:
        self._owner = owner

    def new_cast_status(self, status: CastStatus) -> None:
        self._owner.handle_cast_status(status)


class _MediaListenerBridge(MediaStatusListener):
    def __init__(self, owner: PyChromecastController) -> None:
        self._owner = owner

    def new_media_status(self, status: MediaStatus) -> None:
        self._owner.handle_media_status(status)

    def load_media_failed(self, queue_item_id: int, error_code: int) -> None:
        _ = queue_item_id, error_code
        self._owner.handle_load_failed()


class _ConnectionListenerBridge(ConnectionStatusListener):
    def __init__(self, owner: PyChromecastController) -> None:
        self._owner = owner

    def new_connection_status(self, status: ConnectionStatus) -> None:
        self._owner.handle_connection_status(status.status)


class PyChromecastController:
    """Wrapper serializado de `pychromecast` para no bloquear el event loop."""

    is_mock: bool = False

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._cast: pychromecast.Chromecast | None = None
        self._browser: Any = None
        self._devices: list[CastDeviceInfo] = []
        self._connection = ConnectionState()
        self._status = MediaPlaybackStatus()
        self._media_listeners: list[MediaStatusCallback] = []
        self._conn_listeners: list[ConnectionStatusCallback] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    def add_media_listener(self, cb: MediaStatusCallback) -> None:
        self._media_listeners.append(cb)

    def add_connection_listener(self, cb: ConnectionStatusCallback) -> None:
        self._conn_listeners.append(cb)

    def _capture_loop(self) -> None:
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    def _dispatch(self, fn: Callable[[], None]) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(fn)
        else:
            fn()

    def _notify_media_listeners(self) -> None:
        snapshot = self._status

        def _notify() -> None:
            for cb in tuple(self._media_listeners):
                cb(snapshot)

        self._dispatch(_notify)

    def handle_cast_status(self, status: CastStatus) -> None:
        if status.volume_level is None:
            return
        self._status = replace(
            self._status,
            volume_level=_clamp_volume(status.volume_level),
            volume_muted=bool(status.volume_muted),
        )
        self._notify_media_listeners()

    def handle_media_status(self, status: MediaStatus) -> None:
        self._status = _snapshot_from_pychromecast(status, self._status)
        self._notify_media_listeners()

    def handle_load_failed(self) -> None:
        self._status = replace(self._status, player_state="IDLE", idle_reason="ERROR")
        self._notify_media_listeners()

    def handle_connection_status(self, status_name: str) -> None:
        self._connection = replace(self._connection, status=str(status_name))
        snapshot = self._connection

        def _notify() -> None:
            for cb in tuple(self._conn_listeners):
                cb(snapshot)

        self._dispatch(_notify)

    def _discover_sync(self, timeout: float) -> list[CastDeviceInfo]:
        chromecasts, browser = pychromecast.get_chromecasts(timeout=timeout)
        try:
            return [_device_from_cast(cast) for cast in chromecasts]
        finally:
            browser.stop_discovery()

    def _connect_sync(
        self,
        name: str | None,
        host: str | None,
    ) -> tuple[pychromecast.Chromecast, Any, CastDeviceInfo]:
        friendly_names = [name] if name else None
        known_hosts = [host] if host else None
        chromecasts, browser = pychromecast.get_listed_chromecasts(
            friendly_names=friendly_names,
            known_hosts=known_hosts,
            discovery_timeout=5.0,
        )
        if not chromecasts:
            browser.stop_discovery()
            raise RuntimeError("No se encontró el Chromecast solicitado en la red local.")
        cast = chromecasts[0]
        cast.wait(timeout=10.0)
        return cast, browser, _device_from_cast(cast)

    def _disconnect_sync(self) -> None:
        if self._cast is not None:
            try:
                self._cast.disconnect(timeout=3.0)
            except Exception:
                pass
            self._cast = None
        if self._browser is not None:
            try:
                self._browser.stop_discovery()
            except Exception:
                pass
            self._browser = None

    def _require_cast(self) -> pychromecast.Chromecast:
        if self._cast is None:
            raise RuntimeError("No hay ningún Chromecast conectado.")
        return self._cast

    async def discover(self, timeout: float = 5.0) -> list[CastDeviceInfo]:
        self._capture_loop()
        async with self._lock:
            devices = await asyncio.to_thread(self._discover_sync, timeout)
            self._devices = devices
            return list(devices)

    async def connect(
        self,
        name: str | None = None,
        host: str | None = None,
    ) -> CastDeviceInfo:
        self._capture_loop()
        async with self._lock:
            await asyncio.to_thread(self._disconnect_sync)
            cast, browser, info = await asyncio.to_thread(self._connect_sync, name, host)
            self._cast = cast
            self._browser = browser
            cast.media_controller.register_status_listener(_MediaListenerBridge(self))
            cast.socket_client.register_connection_listener(_ConnectionListenerBridge(self))
            cast.socket_client.receiver_controller.register_status_listener(
                _CastStatusListenerBridge(self)
            )
            cast_status = cast.socket_client.receiver_controller.status
            if cast_status is not None and cast_status.volume_level is not None:
                self._status = replace(
                    self._status,
                    volume_level=_clamp_volume(cast_status.volume_level),
                    volume_muted=bool(cast_status.volume_muted),
                )
            self._connection = ConnectionState(
                status="CONNECTED",
                device_name=info.name,
                host=info.host,
            )
            self.handle_connection_status("CONNECTED")
            return info

    async def disconnect(self) -> None:
        async with self._lock:
            await asyncio.to_thread(self._disconnect_sync)
            self._connection = ConnectionState(status="DISCONNECTED")
            self.handle_connection_status("DISCONNECTED")

    async def play_media(
        self,
        url: str,
        *,
        title: str,
        thumb: str | None = None,
        duration: float | None = None,
    ) -> None:
        _ = duration
        self._capture_loop()
        async with self._lock:
            cast = self._require_cast()

            def _do_play() -> None:
                cast.media_controller.play_media(
                    url,
                    "video/mp4",
                    title=title,
                    thumb=thumb,
                    stream_type="BUFFERED",
                )
                cast.media_controller.block_until_active(timeout=10.0)

            await asyncio.to_thread(_do_play)

    async def pause(self) -> None:
        async with self._lock:
            cast = self._cast
            if cast is None or not _has_active_media_session(cast):
                return
            try:
                await asyncio.to_thread(cast.media_controller.pause)
            except PyChromecastError as exc:
                logger.warning("Ignorando error en pause(): %s", exc)

    async def play(self) -> None:
        async with self._lock:
            cast = self._cast
            if cast is None or not _has_active_media_session(cast):
                return
            try:
                await asyncio.to_thread(cast.media_controller.play)
            except PyChromecastError as exc:
                logger.warning("Ignorando error en play(): %s", exc)

    async def stop(self) -> None:
        async with self._lock:
            cast = self._cast
            if cast is not None and _has_active_media_session(cast):
                try:
                    await asyncio.to_thread(cast.media_controller.stop)
                except PyChromecastError as exc:
                    logger.warning("Ignorando error en stop(): %s", exc)
            self._status = replace(
                self._status,
                player_state="IDLE",
                idle_reason="CANCELLED",
                current_time=0.0,
            )
            self._notify_media_listeners()

    async def seek(self, position: float) -> None:
        async with self._lock:
            cast = self._cast
            if cast is None or not _has_active_media_session(cast):
                return
            try:
                await asyncio.to_thread(cast.media_controller.seek, max(0.0, float(position)))
            except PyChromecastError as exc:
                logger.warning("Ignorando error en seek(): %s", exc)

    async def set_volume(self, level: float) -> float:
        clamped = round(_clamp_volume(level), 2)
        async with self._lock:
            cast = self._cast
            if cast is None:
                return self._status.volume_level
            try:
                actual = await asyncio.to_thread(
                    cast.socket_client.receiver_controller.set_volume,
                    clamped,
                )
            except PyChromecastError as exc:
                logger.warning("Ignorando error en set_volume(): %s", exc)
                return self._status.volume_level
            self._status = replace(self._status, volume_level=_clamp_volume(actual))
            self._notify_media_listeners()
            return self._status.volume_level

    async def set_volume_muted(self, muted: bool) -> bool:
        flag = bool(muted)
        async with self._lock:
            cast = self._cast
            if cast is None:
                return self._status.volume_muted
            try:
                await asyncio.to_thread(
                    cast.socket_client.receiver_controller.set_volume_muted,
                    flag,
                )
            except PyChromecastError as exc:
                logger.warning("Ignorando error en set_volume_muted(): %s", exc)
                return self._status.volume_muted
            self._status = replace(self._status, volume_muted=flag)
            self._notify_media_listeners()
            return flag

    def get_media_status(self) -> MediaPlaybackStatus:
        return self._status

    def get_connection_state(self) -> ConnectionState:
        return self._connection

    def get_discovered_devices(self) -> list[CastDeviceInfo]:
        return list(self._devices)


# ------------------------------------------------------------------
# Factory
# ------------------------------------------------------------------


def is_mock_cast_enabled() -> bool:
    """Devuelve True cuando `BARCAST_MOCK_CAST` está activo."""
    return os.environ.get("BARCAST_MOCK_CAST", "").strip().lower() in {"1", "true", "yes"}


def create_chromecast_backend(*, use_mock: bool | None = None) -> ChromecastBackend:
    """Crea el backend real o simulado según argumento o variable de entorno."""
    if use_mock is None:
        use_mock = is_mock_cast_enabled()
    if use_mock:
        return MockChromecastController()
    return PyChromecastController()
