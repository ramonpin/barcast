"""Abstracción de Chromecast (`pychromecast` real en hilo serializado + simulador)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse

import pychromecast
from pychromecast.config import APP_MEDIA_RECEIVER
from pychromecast.controllers import BaseController
from pychromecast.controllers.media import MediaStatus, MediaStatusListener
from pychromecast.controllers.receiver import CastStatus, CastStatusListener
from pychromecast.error import PyChromecastError
from pychromecast.response_handler import WaitResponse
from pychromecast.socket_client import ConnectionStatus, ConnectionStatusListener

logger = logging.getLogger(__name__)

DEFAULT_PRELOAD_TIME_SEC = 15.0
MEDIA_NAMESPACE = "urn:x-cast:com.google.cast.media"
BARCAST_CONTROL_NAMESPACE = "urn:x-cast:com.barcast.control"
DEFAULT_CAST_APP_ID = APP_MEDIA_RECEIVER
_APP_ID_RE = re.compile(r"^[0-9A-Fa-f]{8}$")


def normalize_cast_app_id(raw: str | None) -> str:
    """Valida y normaliza el Application ID de Chromecast (vacío o 8 hex en mayúsculas)."""
    clean = (raw or "").strip()
    if not clean:
        return ""
    if not _APP_ID_RE.match(clean):
        raise ValueError(
            "El Application ID de Chromecast debe tener 8 caracteres hexadecimales "
            "(o dejarse vacío)."
        )
    return clean.upper()


@dataclass(slots=True, frozen=True)
class CastQueueItem:
    """Ítem a enviar en la cola nativa de Chromecast."""

    url: str
    slot_id: int
    content_type: str = "video/mp4"
    duration: float | None = None
    preload_time: float = DEFAULT_PRELOAD_TIME_SEC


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
    current_item_id: int | None = None
    active_slot_id: int | None = None
    loading_item_id: int | None = None


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def extract_slot_id(
    custom_data: Mapping[str, Any] | None,
    content_id: str | None,
) -> int | None:
    """Extrae `barcast_slot` de `customData` o del query param `?slot=` de `content_id`."""
    if isinstance(custom_data, Mapping):
        slot = _coerce_int(custom_data.get("barcast_slot"))
        if slot is not None:
            return slot
    if not content_id:
        return None
    params = parse_qs(urlparse(content_id).query)
    raw_slots = params.get("slot")
    if not raw_slots:
        return None
    return _coerce_int(raw_slots[0])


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

    @property
    def uses_custom_receiver(self) -> bool: ...
    def set_app_id(self, app_id: str | None) -> None: ...
    def get_app_id(self) -> str: ...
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
        title: str | None = None,
        thumb: str | None = None,
        duration: float | None = None,
    ) -> None: ...
    async def load_queue(self, items: list[CastQueueItem]) -> None: ...
    async def queue_insert(self, item: CastQueueItem) -> int | None: ...
    async def queue_remove(self, item_ids: list[int]) -> None: ...
    async def queue_next(self) -> bool: ...
    def get_queued_item_ids(self) -> dict[int, int]: ...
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


def build_receiver_url(
    settings: Mapping[str, str],
    target_ip: str | None = None,
) -> str:
    """Construye la URL HTTP del receptor personalizado para Google Cast Console."""
    host = resolve_advertise_host(settings, target_ip=target_ip, allow_loopback=False)
    port = _resolve_port(settings)
    return f"http://{host}:{port}/receiver"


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
        self._item_id_counter = 0
        self._queue: list[tuple[int, CastQueueItem]] = []
        self._queue_index: int = -1
        self._started_at: float | None = None
        self._base_position: float = 0.0
        self._custom_app_id: str = ""
        self.custom_volume_messages: list[dict[str, Any]] = []
        self._media_listeners: list[MediaStatusCallback] = []
        self._conn_listeners: list[ConnectionStatusCallback] = []

    @property
    def uses_custom_receiver(self) -> bool:
        return bool(self._custom_app_id)

    def set_app_id(self, app_id: str | None) -> None:
        self._custom_app_id = normalize_cast_app_id(app_id)

    def get_app_id(self) -> str:
        return self._custom_app_id or DEFAULT_CAST_APP_ID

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

    def _clear_queue_state(self) -> None:
        self._queue = []
        self._queue_index = -1

    def _activate_queue_index(self, idx: int) -> None:
        cast_item_id, item = self._queue[idx]
        self._queue_index = idx
        self._started_at = self._clock()
        self._base_position = 0.0
        self._status = replace(
            self._status,
            player_state="PLAYING",
            idle_reason=None,
            content_id=item.url,
            title=None,
            current_time=0.0,
            duration=float(item.duration) if item.duration and item.duration > 0 else 120.0,
            current_item_id=cast_item_id,
            active_slot_id=item.slot_id,
        )

    def _advance_position(self) -> bool:
        """Actualiza `current_time`; avanza cola nativa o marca `FINISHED` al final."""
        if self._status.player_state != "PLAYING" or self._started_at is None:
            return False
        elapsed = max(0.0, self._clock() - self._started_at)
        pos = self._base_position + elapsed
        if self._status.duration > 0 and pos >= self._status.duration:
            if 0 <= self._queue_index + 1 < len(self._queue):
                self._activate_queue_index(self._queue_index + 1)
                return True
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
        self._clear_queue_state()
        self._connection = ConnectionState(status="DISCONNECTED")
        self._status = replace(
            self._status,
            player_state="IDLE",
            idle_reason=None,
            current_time=0.0,
            current_item_id=None,
            active_slot_id=None,
        )
        self._emit_connection()

    async def play_media(
        self,
        url: str,
        *,
        title: str | None = None,
        thumb: str | None = None,
        duration: float | None = None,
    ) -> None:
        _ = thumb
        self._clear_queue_state()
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
            current_item_id=None,
            active_slot_id=extract_slot_id(None, url),
        )
        self._emit_media()

    def _allocate_item_id(self) -> int:
        self._item_id_counter += 1
        return self._item_id_counter

    async def load_queue(self, items: list[CastQueueItem]) -> None:
        if not items:
            return
        self._queue = [(self._allocate_item_id(), item) for item in items]
        self._session_counter += 1
        self._status = replace(self._status, media_session_id=self._session_counter)
        self._activate_queue_index(0)
        self._emit_media()

    async def queue_insert(self, item: CastQueueItem) -> int | None:
        cid = self._allocate_item_id()
        self._queue.append((cid, item))
        return cid

    async def queue_remove(self, item_ids: list[int]) -> None:
        if not item_ids:
            return
        remove_set = set(item_ids)
        new_queue: list[tuple[int, CastQueueItem]] = []
        new_index = self._queue_index
        for idx, entry in enumerate(self._queue):
            if entry[0] in remove_set and idx != self._queue_index:
                if idx < self._queue_index:
                    new_index -= 1
                continue
            new_queue.append(entry)
        self._queue = new_queue
        self._queue_index = new_index if self._queue else -1

    async def queue_next(self) -> bool:
        return self.simulate_queue_advance()

    def simulate_queue_advance(self) -> bool:
        """Avanza al siguiente ítem precargado en la misma sesión Cast (para tests)."""
        if 0 <= self._queue_index + 1 < len(self._queue):
            self._activate_queue_index(self._queue_index + 1)
            self._emit_media()
            return True
        return False

    def get_queued_item_ids(self) -> dict[int, int]:
        return {item.slot_id: cid for cid, item in self._queue}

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
        self._clear_queue_state()
        self._status = replace(
            self._status,
            player_state="IDLE",
            idle_reason="CANCELLED",
            current_time=0.0,
            current_item_id=None,
            active_slot_id=None,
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

    def _record_custom_volume(self) -> None:
        if self.uses_custom_receiver:
            self.custom_volume_messages.append(
                {
                    "type": "SET_VOLUME",
                    "level": self._status.volume_level,
                    "muted": self._status.volume_muted,
                }
            )

    async def set_volume(self, level: float) -> float:
        clamped = round(_clamp_volume(level), 2)
        self._status = replace(self._status, volume_level=clamped)
        self._record_custom_volume()
        self._emit_media()
        return clamped

    async def set_volume_muted(self, muted: bool) -> bool:
        flag = bool(muted)
        self._status = replace(self._status, volume_muted=flag)
        self._record_custom_volume()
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


def _build_queue_item_payload(
    item: CastQueueItem,
    *,
    initial_volume: float | None = None,
    initial_muted: bool | None = None,
) -> dict[str, Any]:
    """Construye un `QueueItem` sin `metadata`/`title`/`thumb` para evitar el cartel en TV."""
    media_custom_data: dict[str, Any] = {"barcast_slot": item.slot_id}
    if initial_volume is not None:
        media_custom_data["initial_volume"] = _clamp_volume(initial_volume)
    if initial_muted is not None:
        media_custom_data["initial_muted"] = bool(initial_muted)
    return {
        "media": {
            "contentId": item.url,
            "contentType": item.content_type,
            "streamType": "BUFFERED",
            "customData": media_custom_data,
        },
        "autoplay": True,
        "startTime": 0,
        "preloadTime": float(item.preload_time),
        "customData": {"barcast_slot": item.slot_id},
    }


def _extract_slot_from_queue_entry(entry: Mapping[str, Any]) -> int | None:
    media_raw = entry.get("media")
    media_map = media_raw if isinstance(media_raw, Mapping) else {}
    slot = extract_slot_id(entry.get("customData"), None)
    if slot is not None:
        return slot
    return extract_slot_id(media_map.get("customData"), media_map.get("contentId"))


def _extract_loading_item_id(status_data: Mapping[str, Any]) -> int | None:
    loading_id = _coerce_int(status_data.get("loadingItemId"))
    if loading_id is not None:
        return loading_id
    extended = status_data.get("extendedStatus")
    if isinstance(extended, Mapping):
        ext_state = str(extended.get("playerState") or "").upper()
        if ext_state in {"LOADING", "BUFFERING"}:
            return _coerce_int(status_data.get("preloadedItemId")) or -1
    return None


def _snapshot_from_raw_status(
    status_data: Mapping[str, Any],
    previous: MediaPlaybackStatus,
    *,
    current_item_id: int | None,
    loading_item_id: int | None,
    active_slot_id: int | None,
) -> MediaPlaybackStatus:
    media_raw = status_data.get("media")
    # No leer `extendedStatus.media` para no cambiar `content_id` antes de salir de IDLE.
    media_data = media_raw if isinstance(media_raw, Mapping) else {}
    meta_raw = media_data.get("metadata")
    meta = meta_raw if isinstance(meta_raw, Mapping) else {}
    raw_title = meta.get("title")
    title = str(raw_title) if raw_title is not None else previous.title
    raw_idle = status_data.get("idleReason")
    idle_reason = str(raw_idle) if raw_idle is not None else None
    media_session_id = (
        _coerce_int(status_data.get("mediaSessionId"))
        if "mediaSessionId" in status_data
        else previous.media_session_id
    )
    raw_content_id = media_data.get("contentId")
    content_id = str(raw_content_id) if raw_content_id else previous.content_id
    raw_current_time = status_data.get("currentTime")
    current_time = (
        float(raw_current_time) if raw_current_time is not None else previous.current_time
    )
    raw_duration = media_data.get("duration")
    duration = float(raw_duration) if raw_duration is not None else previous.duration
    return MediaPlaybackStatus(
        player_state=str(status_data.get("playerState") or previous.player_state),
        idle_reason=idle_reason,
        media_session_id=media_session_id,
        content_id=content_id,
        title=title,
        current_time=current_time,
        duration=duration,
        volume_level=previous.volume_level,
        volume_muted=previous.volume_muted,
        current_item_id=current_item_id,
        active_slot_id=active_slot_id,
        loading_item_id=loading_item_id,
    )


def _snapshot_from_pychromecast(
    status: MediaStatus,
    previous: MediaPlaybackStatus,
    *,
    current_item_id: int | None = None,
    loading_item_id: int | None = None,
    cast_item_id_to_slot: Mapping[int, int] | None = None,
) -> MediaPlaybackStatus:
    meta = status.media_metadata if isinstance(status.media_metadata, dict) else {}
    title = meta.get("title") or previous.title
    resolved_item_id = current_item_id if current_item_id is not None else previous.current_item_id
    resolved_slot = extract_slot_id(status.media_custom_data, status.content_id)
    if resolved_slot is None and resolved_item_id is not None and cast_item_id_to_slot:
        resolved_slot = cast_item_id_to_slot.get(resolved_item_id)
    if resolved_slot is None:
        resolved_slot = previous.active_slot_id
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
        current_item_id=resolved_item_id,
        active_slot_id=resolved_slot,
        loading_item_id=loading_item_id,
    )


class _QueueStateObserver(BaseController):
    """Observador de solo lectura de `MEDIA_STATUS` para leer `currentItemId` e `items`."""

    def __init__(self, owner: PyChromecastController) -> None:
        super().__init__(
            MEDIA_NAMESPACE,
            supporting_app_id=None,
            app_must_match=False,
        )
        self._owner = owner

    def receive_message(self, _message: Any, _data: dict[str, Any]) -> bool:
        if _data.get("type") != "MEDIA_STATUS":
            return False
        statuses = _data.get("status")
        if isinstance(statuses, list) and statuses and isinstance(statuses[0], Mapping):
            self._owner.handle_raw_media_status(statuses[0])
            return True
        return False


class _CastStatusListenerBridge(CastStatusListener):
    def __init__(self, owner: PyChromecastController) -> None:
        self._owner = owner

    def new_cast_status(self, status: CastStatus) -> None:
        self._owner.handle_cast_status(status)


class _MediaListenerBridge(MediaStatusListener):
    def __init__(self, owner: PyChromecastController) -> None:
        self._owner = owner

    def new_media_status(self, status: MediaStatus) -> None:
        # `_QueueStateObserver` procesa cada `MEDIA_STATUS` atómicamente con campos de cola.
        _ = status

    def load_media_failed(self, queue_item_id: int, error_code: int) -> None:
        _ = queue_item_id, error_code
        self._owner.handle_load_failed()


class _ConnectionListenerBridge(ConnectionStatusListener):
    def __init__(self, owner: PyChromecastController) -> None:
        self._owner = owner

    def new_connection_status(self, status: ConnectionStatus) -> None:
        self._owner.handle_connection_status(status.status)


class _BarcastControlController(BaseController):
    """Canal JSON personalizado para volumen/silencio por software sin HUD en TV."""

    def __init__(self, owner: PyChromecastController) -> None:
        super().__init__(
            BARCAST_CONTROL_NAMESPACE,
            supporting_app_id=None,
            app_must_match=False,
        )
        self._owner = owner

    def receive_message(self, _message: Any, _data: dict[str, Any]) -> bool:
        if _data.get("type") != "VOLUME_STATUS":
            return False
        self._owner.handle_custom_volume_status(_data)
        return True

    def send_volume(self, level: float, muted: bool) -> None:
        if not self.is_active:
            return
        payload = {
            "type": "SET_VOLUME",
            "level": _clamp_volume(level),
            "muted": bool(muted),
        }
        self.send_message_nocheck(payload, inc_session_id=False)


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
        self._custom_app_id: str = ""
        self._control_controller = _BarcastControlController(self)
        self._current_item_id: int | None = None
        self._loading_item_id: int | None = None
        self._slot_to_cast_item_id: dict[int, int] = {}
        self._cast_item_id_to_slot: dict[int, int] = {}
        self._media_listeners: list[MediaStatusCallback] = []
        self._conn_listeners: list[ConnectionStatusCallback] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def uses_custom_receiver(self) -> bool:
        return bool(self._custom_app_id)

    def get_app_id(self) -> str:
        return self._custom_app_id or DEFAULT_CAST_APP_ID

    def _apply_app_id_to_cast(self) -> None:
        cast = self._cast
        if cast is None:
            return
        if self._custom_app_id:
            cast.media_controller.supporting_app_id = self._custom_app_id
            cast.media_controller.app_must_match = True
            self._control_controller.supporting_app_id = self._custom_app_id
            self._control_controller.app_must_match = True
        else:
            cast.media_controller.supporting_app_id = DEFAULT_CAST_APP_ID
            cast.media_controller.app_must_match = False
            self._control_controller.supporting_app_id = None
            self._control_controller.app_must_match = False

    def set_app_id(self, app_id: str | None) -> None:
        self._custom_app_id = normalize_cast_app_id(app_id)
        self._apply_app_id_to_cast()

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
        if self.uses_custom_receiver or status.volume_level is None:
            return
        self._status = replace(
            self._status,
            volume_level=_clamp_volume(status.volume_level),
            volume_muted=bool(status.volume_muted),
        )
        self._notify_media_listeners()

    def handle_custom_volume_status(self, data: Mapping[str, Any]) -> None:
        """Sincroniza el volumen software confirmado por el receptor personalizado."""
        level = data.get("level")
        muted = data.get("muted")
        new_level = (
            _clamp_volume(level) if isinstance(level, (int, float)) else self._status.volume_level
        )
        new_muted = bool(muted) if isinstance(muted, bool) else self._status.volume_muted
        self._status = replace(self._status, volume_level=new_level, volume_muted=new_muted)
        self._notify_media_listeners()

    def _clear_queue_maps(self) -> None:
        self._current_item_id = None
        self._loading_item_id = None
        self._slot_to_cast_item_id = {}
        self._cast_item_id_to_slot = {}

    def _rebuild_queue_maps(self, items: list[Any]) -> None:
        slot_to_cid: dict[int, int] = {}
        cid_to_slot: dict[int, int] = {}
        for entry in items:
            if not isinstance(entry, Mapping):
                continue
            cid = _coerce_int(entry.get("itemId"))
            slot = _extract_slot_from_queue_entry(entry)
            if cid is not None and slot is not None:
                slot_to_cid[slot] = cid
                cid_to_slot[cid] = slot
        self._slot_to_cast_item_id = slot_to_cid
        self._cast_item_id_to_slot = cid_to_slot

    def _resolve_raw_slot(self, status_data: Mapping[str, Any]) -> int | None:
        media_raw = status_data.get("media")
        if isinstance(media_raw, Mapping):
            slot = extract_slot_id(media_raw.get("customData"), media_raw.get("contentId"))
            if slot is not None:
                return slot
        if self._current_item_id is not None:
            return self._cast_item_id_to_slot.get(self._current_item_id)
        return None

    def handle_raw_media_status(
        self,
        status_data: Mapping[str, Any],
        *,
        notify: bool = True,
    ) -> None:
        """Actualiza atómicamente estado de reproducción, `loadingItemId` y cola."""
        if "currentItemId" in status_data:
            self._current_item_id = _coerce_int(status_data.get("currentItemId"))
        self._loading_item_id = _extract_loading_item_id(status_data)

        raw_items = status_data.get("items")
        has_items = isinstance(raw_items, list) and len(raw_items) > 0
        if isinstance(raw_items, list):
            self._rebuild_queue_maps(raw_items)

        player_state = str(status_data.get("playerState") or self._status.player_state)
        if player_state == "IDLE" and not has_items and self._loading_item_id is None:
            self._clear_queue_maps()

        resolved_slot = self._resolve_raw_slot(status_data)
        if resolved_slot is None and player_state != "IDLE":
            resolved_slot = self._status.active_slot_id

        self._status = _snapshot_from_raw_status(
            status_data,
            self._status,
            current_item_id=self._current_item_id,
            loading_item_id=self._loading_item_id,
            active_slot_id=resolved_slot,
        )
        if notify:
            self._notify_media_listeners()

    def handle_media_status(self, status: MediaStatus) -> None:
        self._status = _snapshot_from_pychromecast(
            status,
            self._status,
            current_item_id=self._current_item_id,
            loading_item_id=self._loading_item_id,
            cast_item_id_to_slot=self._cast_item_id_to_slot,
        )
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
            cast.register_handler(_QueueStateObserver(self))
            cast.register_handler(self._control_controller)
            self._apply_app_id_to_cast()
            cast.media_controller.register_status_listener(_MediaListenerBridge(self))
            cast.socket_client.register_connection_listener(_ConnectionListenerBridge(self))
            cast.socket_client.receiver_controller.register_status_listener(
                _CastStatusListenerBridge(self)
            )
            cast_status = cast.socket_client.receiver_controller.status
            if (
                not self.uses_custom_receiver
                and cast_status is not None
                and cast_status.volume_level is not None
            ):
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
            self._clear_queue_maps()
            self._status = replace(
                self._status,
                player_state="IDLE",
                idle_reason=None,
                current_time=0.0,
                current_item_id=None,
                active_slot_id=None,
                loading_item_id=None,
            )
            self._connection = ConnectionState(status="DISCONNECTED")
            self.handle_connection_status("DISCONNECTED")

    def _consume_response_status(self, response: dict[str, Any] | None) -> None:
        if not isinstance(response, Mapping):
            return
        statuses = response.get("status")
        if isinstance(statuses, list) and statuses and isinstance(statuses[0], Mapping):
            self.handle_raw_media_status(statuses[0], notify=False)

    def _sync_custom_volume_sync(self) -> None:
        if not self.uses_custom_receiver or not self._control_controller.is_active:
            return
        try:
            self._control_controller.send_volume(
                self._status.volume_level,
                self._status.volume_muted,
            )
        except PyChromecastError as exc:
            logger.warning("Ignorando error al sincronizar volumen en receptor: %s", exc)

    async def play_media(
        self,
        url: str,
        *,
        title: str | None = None,
        thumb: str | None = None,
        duration: float | None = None,
    ) -> None:
        _ = title, thumb, duration
        self._capture_loop()
        async with self._lock:
            cast = self._require_cast()
            self._clear_queue_maps()

            def _do_play() -> None:
                cast.media_controller.play_media(
                    url,
                    "video/mp4",
                    stream_type="BUFFERED",
                )
                cast.media_controller.block_until_active(timeout=10.0)
                self._sync_custom_volume_sync()

            await asyncio.to_thread(_do_play)

    def _build_payload_for_mode(self, item: CastQueueItem) -> dict[str, Any]:
        if self.uses_custom_receiver:
            return _build_queue_item_payload(
                item,
                initial_volume=self._status.volume_level,
                initial_muted=self._status.volume_muted,
            )
        return _build_queue_item_payload(item)

    def _send_queue_load_sync(
        self,
        cast: pychromecast.Chromecast,
        items: list[CastQueueItem],
    ) -> None:
        payload = {
            "type": "QUEUE_LOAD",
            "items": [self._build_payload_for_mode(item) for item in items],
            "startIndex": 0,
            "repeatMode": "REPEAT_OFF",
            "currentTime": 0,
        }
        handler = WaitResponse(15.0, "queue load")
        cast.media_controller.send_message(
            payload,
            inc_session_id=True,
            callback_function=handler.callback,
        )
        handler.wait_response()
        resp = handler.response
        if isinstance(resp, Mapping) and resp.get("type") in {"INVALID_REQUEST", "LOAD_FAILED"}:
            raise PyChromecastError(f"QUEUE_LOAD rechazado: {resp.get('type')}")
        self._consume_response_status(resp)
        cast.media_controller.block_until_active(timeout=10.0)
        self._sync_custom_volume_sync()

    async def load_queue(self, items: list[CastQueueItem]) -> None:
        if not items:
            return
        self._capture_loop()
        async with self._lock:
            cast = self._require_cast()
            self._clear_queue_maps()

            def _do_load() -> None:
                try:
                    self._send_queue_load_sync(cast, items)
                except PyChromecastError as exc:
                    logger.warning("QUEUE_LOAD falló (%s); usando play_media directo.", exc)
                    cast.media_controller.play_media(
                        items[0].url,
                        "video/mp4",
                        stream_type="BUFFERED",
                    )
                    cast.media_controller.block_until_active(timeout=10.0)

            await asyncio.to_thread(_do_load)

    async def queue_insert(self, item: CastQueueItem) -> int | None:
        self._capture_loop()
        async with self._lock:
            cast = self._cast
            if cast is None or not _has_active_media_session(cast):
                return None

            def _do_insert() -> int | None:
                payload = {
                    "type": "QUEUE_INSERT",
                    "mediaSessionId": cast.media_controller.status.media_session_id,
                    "items": [self._build_payload_for_mode(item)],
                }
                handler = WaitResponse(10.0, "queue insert")
                cast.media_controller.send_message(
                    payload,
                    inc_session_id=True,
                    callback_function=handler.callback,
                )
                handler.wait_response()
                self._consume_response_status(handler.response)
                return self._slot_to_cast_item_id.get(item.slot_id)

            try:
                return await asyncio.to_thread(_do_insert)
            except PyChromecastError as exc:
                logger.warning("Ignorando error en queue_insert(): %s", exc)
                return None

    async def queue_remove(self, item_ids: list[int]) -> None:
        if not item_ids:
            return
        async with self._lock:
            cast = self._cast
            if cast is None or not _has_active_media_session(cast):
                return

            def _do_remove() -> None:
                payload = {
                    "type": "QUEUE_REMOVE",
                    "mediaSessionId": cast.media_controller.status.media_session_id,
                    "itemIds": list(item_ids),
                }
                handler = WaitResponse(10.0, "queue remove")
                cast.media_controller.send_message(
                    payload,
                    inc_session_id=True,
                    callback_function=handler.callback,
                )
                handler.wait_response()
                self._consume_response_status(handler.response)

            try:
                await asyncio.to_thread(_do_remove)
            except PyChromecastError as exc:
                logger.warning("Ignorando error en queue_remove(): %s", exc)
                return
            for cid in item_ids:
                slot = self._cast_item_id_to_slot.pop(cid, None)
                if slot is not None:
                    self._slot_to_cast_item_id.pop(slot, None)

    async def queue_next(self) -> bool:
        async with self._lock:
            cast = self._cast
            if cast is None or not _has_active_media_session(cast):
                return False
            try:
                await asyncio.to_thread(cast.media_controller.queue_next, 10.0)
            except PyChromecastError as exc:
                logger.warning("Ignorando error en queue_next(): %s", exc)
                return False
            return True

    def get_queued_item_ids(self) -> dict[int, int]:
        return dict(self._slot_to_cast_item_id)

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
            self._clear_queue_maps()
            self._status = replace(
                self._status,
                player_state="IDLE",
                idle_reason="CANCELLED",
                current_time=0.0,
                current_item_id=None,
                active_slot_id=None,
                loading_item_id=None,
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
            if self.uses_custom_receiver:
                self._status = replace(self._status, volume_level=clamped)
                if self._cast is not None:
                    await asyncio.to_thread(self._sync_custom_volume_sync)
                self._notify_media_listeners()
                return self._status.volume_level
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
            if self.uses_custom_receiver:
                self._status = replace(self._status, volume_muted=flag)
                if self._cast is not None:
                    await asyncio.to_thread(self._sync_custom_volume_sync)
                self._notify_media_listeners()
                return flag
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
