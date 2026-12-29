"""Motor autónomo de reproducción (FSM), crash recovery e inyector de anuncios."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from app.chromecast import (
    DEFAULT_PRELOAD_TIME_SEC,
    CastQueueItem,
    ChromecastBackend,
    MediaPlaybackStatus,
    build_server_base_url,
    extract_slot_id,
)
from app.database import Database, MediaFile, PlayerStateRow, QueueItem, utc_now_iso
from app.events import EventBus

logger = logging.getLogger(__name__)

MAX_CONSECUTIVE_ERRORS = 3
MAX_TRACKED_SLOTS = 16


class PlayerFSMState(StrEnum):
    """Estados explícitos de la máquina de estados del reproductor."""

    STOPPED = "STOPPED"
    LOADING = "LOADING"
    PLAYING = "PLAYING"
    PAUSED = "PAUSED"
    ADVANCING = "ADVANCING"
    RECONNECTING = "RECONNECTING"


@dataclass(slots=True, frozen=True)
class CrashRecoveryReport:
    """Resumen de la recuperación automática ejecutada en el `lifespan`."""

    removed_tmp_files: int
    failed_jobs: int
    queue_items_restored: int


def _unlink_matching(directory: Path, pattern: str) -> int:
    if not directory.is_dir():
        return 0
    removed = 0
    for candidate in directory.glob(pattern):
        if candidate.is_file():
            try:
                candidate.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def run_crash_recovery(db: Database) -> CrashRecoveryReport:
    """Limpia temporales huérfanos, recupera jobs `running` y valida estado persistido."""
    settings = db.get_settings()
    removed_tmp = 0
    for key in ("videos_cast_folder", "ads_cast_folder"):
        removed_tmp += _unlink_matching(Path(settings[key]), "*.tmp.mp4")
    for key in ("videos_raw_folder", "ads_raw_folder"):
        removed_tmp += _unlink_matching(Path(settings[key]), "*.upload.tmp")

    failed_jobs = db.recover_running_conversion_jobs()
    queue = db.list_queue()
    state = db.get_player_state()
    if state.current_queue_item_id is not None:
        valid_ids = {item.id for item in queue}
        if state.current_queue_item_id not in valid_ids:
            db.update_player_state(
                current_queue_item_id=None,
                current_media_id=None,
                current_is_ad=False,
            )

    return CrashRecoveryReport(
        removed_tmp_files=removed_tmp,
        failed_jobs=failed_jobs,
        queue_items_restored=len(queue),
    )


# ------------------------------------------------------------------
# Utilidades de parsing y reglas de anuncios
# ------------------------------------------------------------------


def _parse_int(raw: str | None, default: int, *, minimum: int = 0) -> int:
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, value)


def _parse_signed_int(raw: str | None, default: int, *, low: int, high: int) -> int:
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(low, min(high, value))


def parse_hhmm(raw: str | None) -> int | None:
    """Convierte `HH:MM` a minutos desde medianoche (`0..1439`)."""
    if not raw or ":" not in raw:
        return None
    parts = raw.strip().split(":", 1)
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None


def is_within_schedule(settings: Mapping[str, str], now: datetime) -> bool:
    """Evalúa horario comercial con soporte explícito para cruce de medianoche."""
    if settings.get("ads_schedule_enabled", "0") != "1":
        return True
    start = parse_hhmm(settings.get("ads_schedule_start", "18:00"))
    end = parse_hhmm(settings.get("ads_schedule_end", "02:30"))
    if start is None or end is None:
        return True
    cur = now.hour * 60 + now.minute
    if start <= end:
        return start <= cur <= end
    return cur >= start or cur <= end


def passes_short_video_rule(
    settings: Mapping[str, str],
    finished_duration_sec: float | None,
) -> bool:
    """Devuelve False si el vídeo terminado es más corto que el umbral configurado."""
    if settings.get("ads_skip_short_videos_enabled", "0") != "1":
        return True
    if finished_duration_sec is None:
        return True
    threshold = _parse_int(settings.get("ads_short_video_max_sec"), 120, minimum=0)
    return finished_duration_sec >= threshold


def passes_cooldown(
    settings: Mapping[str, str],
    state: PlayerStateRow,
    now: datetime,
) -> bool:
    """Valida el enfriamiento mínimo por número de vídeos y por minutos."""
    min_videos = _parse_int(settings.get("ads_cooldown_videos"), 0, minimum=0)
    if min_videos > 0 and state.videos_since_last_ad < min_videos:
        return False

    min_minutes = _parse_int(settings.get("ads_cooldown_min"), 0, minimum=0)
    if min_minutes > 0 and state.last_ad_at is not None:
        last_dt = _parse_iso_dt(state.last_ad_at)
        if last_dt is not None:
            elapsed_min = (now - last_dt).total_seconds() / 60.0
            if elapsed_min < min_minutes:
                return False
    return True


def _weighted_ad_ids(ads: list[MediaFile]) -> list[int]:
    weighted: list[int] = []
    for ad in ads:
        weight = ad.ad_priority if ad.ad_priority in (1, 2, 3) else 2
        weighted.extend([ad.id] * weight)
    return weighted


def _parse_bag(raw_json: str, valid_ids: set[int]) -> list[int]:
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [int(item) for item in parsed if isinstance(item, int) and item in valid_ids]


class AdInjector:
    """Motor de reglas y selección ponderada/bolsa barajada de anuncios."""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._rng: random.Random = rng or random.Random()

    def now(self) -> datetime:
        """Devuelve la fecha/hora actual del reloj configurado."""
        return self._clock()

    def _mode_triggers(
        self,
        settings: Mapping[str, str],
        state: PlayerStateRow,
        now: datetime,
    ) -> bool:
        mode = settings.get("ads_mode", "every_n")
        if mode == "manual_only":
            return False
        if mode == "every_n":
            every_n = _parse_int(settings.get("ads_every_n"), 3, minimum=1)
            return state.videos_since_last_ad >= every_n
        if mode == "interval_min":
            interval_min = _parse_int(settings.get("ads_interval_min"), 15, minimum=1)
            if state.last_ad_at is None:
                return True
            last_dt = _parse_iso_dt(state.last_ad_at)
            if last_dt is None:
                return True
            return (now - last_dt).total_seconds() / 60.0 >= interval_min
        if mode == "probability":
            prob = _parse_signed_int(settings.get("ads_probability"), 25, low=0, high=100)
            return self._rng.uniform(0.0, 100.0) < prob
        return False

    def should_trigger_break(
        self,
        settings: Mapping[str, str],
        state: PlayerStateRow,
        *,
        finished_duration_sec: float | None,
        now: datetime | None = None,
    ) -> int:
        """Devuelve cuántos anuncios disparar al terminar el vídeo actual (`0` = ninguno)."""
        if settings.get("ads_enabled", "1") != "1":
            return 0
        current_dt = now or self._clock()
        if not is_within_schedule(settings, current_dt):
            return 0
        if not passes_short_video_rule(settings, finished_duration_sec):
            return 0
        if not passes_cooldown(settings, state, current_dt):
            return 0
        if not self._mode_triggers(settings, state, current_dt):
            return 0
        return _parse_int(settings.get("ads_count_per_break"), 1, minimum=1)

    def _pop_from_bag(
        self,
        bag: list[int],
        ads: list[MediaFile],
        last_ad_id: int | None,
    ) -> tuple[int, list[int]]:
        if not bag:
            bag = _weighted_ad_ids(ads)
            self._rng.shuffle(bag)
        if last_ad_id is not None and len(ads) > 1 and bag[0] == last_ad_id:
            for idx in range(1, len(bag)):
                if bag[idx] != last_ad_id:
                    bag[0], bag[idx] = bag[idx], bag[0]
                    break
        chosen = bag.pop(0)
        return chosen, bag

    def pick_next_ad(
        self,
        db: Database,
        settings: Mapping[str, str],
        state: PlayerStateRow,
        *,
        last_ad_id: int | None = None,
    ) -> tuple[MediaFile | None, str]:
        """Selecciona el siguiente anuncio activo respetando prioridad y bolsa barajada."""
        ads = db.list_active_cast_ads()
        if not ads:
            return None, "[]"

        by_id = {ad.id: ad for ad in ads}
        if settings.get("ads_shuffle_bag", "1") == "1":
            bag = _parse_bag(state.shuffle_bag_json, set(by_id))
            chosen_id, remaining = self._pop_from_bag(bag, ads, last_ad_id)
            return by_id[chosen_id], json.dumps(remaining)

        candidates = [ad for ad in ads if ad.id != last_ad_id] if len(ads) > 1 else ads
        weighted = _weighted_ad_ids(candidates)
        chosen_id = self._rng.choice(weighted)
        return by_id[chosen_id], state.shuffle_bag_json


def project_upcoming_ads(
    queue: list[QueueItem],
    current_item_id: int | None,
    settings: Mapping[str, str],
    state: PlayerStateRow,
    active_ads_count: int,
) -> dict[int, int]:
    """Proyecta de forma determinista `{queue_item_id: num_anuncios}` en modo `every_n`."""
    if (
        active_ads_count <= 0
        or settings.get("ads_enabled", "1") != "1"
        or settings.get("ads_mode", "every_n") != "every_n"
    ):
        return {}

    every_n = _parse_int(settings.get("ads_every_n"), 3, minimum=1)
    per_break = _parse_int(settings.get("ads_count_per_break"), 1, minimum=1)
    counter = state.videos_since_last_ad
    projections: dict[int, int] = {}

    start_idx = 0
    if current_item_id is not None:
        for idx, item in enumerate(queue):
            if item.id == current_item_id:
                start_idx = idx
                break

    for item in queue[start_idx:]:
        if item.source == "ad_manual" or item.media.media_type == "ad":
            counter = 0
            continue
        counter += 1
        if counter >= every_n:
            projections[item.id] = per_break
            counter = 0

    return projections


def describe_ad_status(
    settings: Mapping[str, str],
    state: PlayerStateRow,
    active_ads_count: int,
) -> str:
    """Devuelve un resumen corto del estado del motor de anuncios para la UI."""
    if settings.get("ads_enabled", "1") != "1":
        return "Anuncios desactivados"
    if active_ads_count == 0:
        return "Sin anuncios activos en cast/"
    mode = settings.get("ads_mode", "every_n")
    if mode == "every_n":
        every_n = _parse_int(settings.get("ads_every_n"), 3, minimum=1)
        remaining = max(0, every_n - state.videos_since_last_ad)
        return (
            "Próximo anuncio: al terminar" if remaining <= 1 else f"Anuncio en {remaining} vídeos"
        )
    if mode == "interval_min":
        return f"Modo intervalo ({settings.get('ads_interval_min', '15')} min)"
    if mode == "probability":
        return f"Modo probabilidad ({settings.get('ads_probability', '25')}%)"
    return "Anuncios: solo manual"


# ------------------------------------------------------------------
# Máquina de estados del reproductor (`PlayerEngine`)
# ------------------------------------------------------------------


def _clamp_volume(level: float) -> float:
    return max(0.0, min(1.0, round(float(level), 2)))


@dataclass(slots=True, frozen=True)
class PlannedSlot:
    """Elemento planificado para la cola nativa sin efectos secundarios prematuros."""

    slot_id: int
    media: MediaFile
    is_ad: bool
    queue_item_id: int | None
    is_auto_ad: bool = False
    new_videos_since_last_ad: int | None = None
    record_last_ad_at: bool = False
    new_shuffle_bag_json: str | None = None
    next_pending_auto_ads: int | None = None
    loop_media_ids: tuple[int, ...] = ()


def _same_planned_target(a: PlannedSlot | None, b: PlannedSlot | None) -> bool:
    if a is None or b is None:
        return a is b
    return (
        a.media.id == b.media.id
        and a.is_ad == b.is_ad
        and a.queue_item_id == b.queue_item_id
        and a.is_auto_ad == b.is_auto_ad
        and a.loop_media_ids == b.loop_media_ids
    )


class PlayerEngine:
    """Orquesta reproducción autónoma, cola persistida, volumen y anuncios."""

    def __init__(
        self,
        db: Database,
        chromecast: ChromecastBackend,
        event_bus: EventBus,
        *,
        ad_injector: AdInjector | None = None,
        on_state_change: Callable[[], None] | None = None,
        on_heartbeat_signals: Callable[[], None] | None = None,
    ) -> None:
        self.db = db
        self.chromecast = chromecast
        self.event_bus = event_bus
        self.ad_injector = ad_injector or AdInjector()
        self._on_state_change = on_state_change
        self._on_heartbeat_signals = on_heartbeat_signals

        self.fsm_state: PlayerFSMState = PlayerFSMState.STOPPED
        self._lock = asyncio.Lock()
        self._loop_task: asyncio.Task[None] | None = None
        self._reconnect_task: asyncio.Task[bool] | None = None
        self._pending_status_queue: asyncio.Queue[MediaPlaybackStatus] = asyncio.Queue()
        self._wake_event = asyncio.Event()
        self._needs_preload_sync = False
        self._last_heartbeat_at = 0.0

        self._pre_load_session_id: int | None = None
        self._active_media_session_id: int | None = None
        self._handled_finished_session_id: int | None = None
        self._consecutive_errors = 0
        self._pending_auto_ads_remaining = 0
        self._ad_volume_active = False
        self._last_ad_media_id: int | None = None

        self._slot_counter = 0
        self._current_slot: PlannedSlot | None = None
        self._preloaded_slot: PlannedSlot | None = None
        self._preloaded_cast_item_id: int | None = None
        self._slots_by_id: dict[int, PlannedSlot] = {}

    def _notify_ui(self) -> None:
        if self._on_state_change is not None:
            self._on_state_change()

    def _notify_signals(self) -> None:
        if self._on_heartbeat_signals is not None:
            self._on_heartbeat_signals()
        elif self._on_state_change is not None:
            self._on_state_change()

    def _get_current_media_unsafe(self) -> MediaFile | None:
        media_id = self.db.get_player_state().current_media_id
        return self.db.get_media_by_id(media_id) if media_id is not None else None

    def get_current_media(self) -> MediaFile | None:
        return self._get_current_media_unsafe()

    def queue_media_status(self, status: MediaPlaybackStatus) -> None:
        """Encola un evento de `MediaStatusListener` y despierta el bucle al instante."""
        self._pending_status_queue.put_nowait(status)
        self._wake_event.set()

    def request_preload_sync(self) -> None:
        """Solicita recalcular y sustituir en caliente el siguiente ítem precargado."""
        self._needs_preload_sync = True
        self._wake_event.set()

    def _get_saved_chromecast(self) -> tuple[str | None, str | None]:
        settings = self.db.get_settings()
        saved_name = settings.get("chromecast_name", "").strip() or None
        saved_ip = settings.get("chromecast_ip", "").strip() or None
        return saved_name, saved_ip

    async def reconnect_saved_chromecast(self) -> bool:
        saved_name, saved_ip = self._get_saved_chromecast()
        if not saved_name and not saved_ip:
            return False
        if self.chromecast.get_connection_state().status == "CONNECTED":
            return True
        try:
            info = await self.chromecast.connect(name=saved_name, host=saved_ip)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "No se pudo reconectar al último Chromecast (%s / %s): %s",
                saved_name,
                saved_ip,
                exc,
            )
            return False
        self.db.set_settings({"chromecast_name": info.name, "chromecast_ip": info.host})
        return True

    def start_saved_reconnect(self) -> asyncio.Task[bool] | None:
        saved_name, saved_ip = self._get_saved_chromecast()
        if not saved_name and not saved_ip:
            return None
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self.reconnect_saved_chromecast())
        return self._reconnect_task

    async def cancel_saved_reconnect(self) -> None:
        if self._reconnect_task is not None:
            if not self._reconnect_task.done():
                self._reconnect_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._reconnect_task
            self._reconnect_task = None

    async def _ensure_connected(self) -> None:
        if self.chromecast.get_connection_state().status == "CONNECTED":
            return
        if self._reconnect_task is not None and not self._reconnect_task.done():
            with suppress(asyncio.CancelledError, Exception):
                await self._reconnect_task
            if self.chromecast.get_connection_state().status == "CONNECTED":
                return
        saved_name, saved_ip = self._get_saved_chromecast()
        if saved_name or saved_ip:
            info = await self.chromecast.connect(name=saved_name, host=saved_ip)
            self.db.set_settings({"chromecast_name": info.name, "chromecast_ip": info.host})
            return
        if self.chromecast.is_mock:
            await self.chromecast.connect()
            return
        raise RuntimeError("No hay ningún Chromecast conectado. Selecciona uno en Ajustes.")

    def _require_cast_media(self, media_id: int) -> MediaFile:
        media = self.db.get_media_by_id(media_id)
        if media is None:
            raise LookupError("Medio no encontrado")
        if media.stage != "cast":
            raise PermissionError("No se pueden reproducir ni encolar archivos en raw/")
        return media

    async def _apply_ad_volume_if_needed(self) -> None:
        settings = self.db.get_settings()
        if settings.get("ads_volume_adjust_enabled", "1") != "1":
            return
        if self._ad_volume_active:
            return
        base_vol = self.chromecast.get_media_status().volume_level
        self.db.update_player_state(base_volume=_clamp_volume(base_vol))
        delta_pct = _parse_signed_int(settings.get("ads_volume_delta_pct"), -12, low=-50, high=50)
        target_vol = _clamp_volume(base_vol + (delta_pct / 100.0))
        await self.chromecast.set_volume(target_vol)
        self._ad_volume_active = True

    async def _restore_base_volume_if_needed(self) -> None:
        if not self._ad_volume_active:
            return
        base_vol = _clamp_volume(self.db.get_player_state().base_volume)
        self._ad_volume_active = False
        if self.chromecast.get_connection_state().status == "CONNECTED":
            await self.chromecast.set_volume(base_vol)

    def _allocate_slot(
        self,
        media: MediaFile,
        *,
        is_ad: bool,
        queue_item_id: int | None,
        is_auto_ad: bool = False,
        new_videos_since_last_ad: int | None = None,
        record_last_ad_at: bool = False,
        new_shuffle_bag_json: str | None = None,
        next_pending_auto_ads: int | None = None,
        loop_media_ids: tuple[int, ...] = (),
    ) -> PlannedSlot:
        self._slot_counter += 1
        slot = PlannedSlot(
            slot_id=self._slot_counter,
            media=media,
            is_ad=is_ad,
            queue_item_id=queue_item_id,
            is_auto_ad=is_auto_ad,
            new_videos_since_last_ad=new_videos_since_last_ad,
            record_last_ad_at=record_last_ad_at,
            new_shuffle_bag_json=new_shuffle_bag_json,
            next_pending_auto_ads=next_pending_auto_ads,
            loop_media_ids=loop_media_ids,
        )
        self._slots_by_id[slot.slot_id] = slot
        if len(self._slots_by_id) > MAX_TRACKED_SLOTS:
            oldest = sorted(self._slots_by_id)[: len(self._slots_by_id) - MAX_TRACKED_SLOTS]
            for old_id in oldest:
                self._slots_by_id.pop(old_id, None)
        return slot

    def _clear_slot_tracking(self) -> None:
        self._current_slot = None
        self._preloaded_slot = None
        self._preloaded_cast_item_id = None
        self._slots_by_id.clear()

    def _build_cast_queue_item(self, slot: PlannedSlot) -> CastQueueItem:
        settings = self.db.get_settings()
        base_url = build_server_base_url(
            settings, target_ip=self.chromecast.get_connection_state().host
        )
        stream_url = f"{base_url}/stream/{slot.media.id}?slot={slot.slot_id}"
        return CastQueueItem(
            url=stream_url,
            slot_id=slot.slot_id,
            content_type="video/mp4",
            duration=slot.media.duration_sec,
            preload_time=DEFAULT_PRELOAD_TIME_SEC,
        )

    def _prepare_loop_media_ids(self) -> tuple[int, ...]:
        state = self.db.get_player_state()
        if state.active_playlist_id is None:
            return ()
        playlist = self.db.get_playlist(state.active_playlist_id)
        if playlist is None or not playlist.loop:
            return ()
        items = self.db.get_playlist_items(playlist.id)
        media_ids = [it.media_id for it in items if it.media.stage == "cast"]
        if not media_ids:
            return ()
        if playlist.shuffle:
            random.shuffle(media_ids)
        return tuple(media_ids)

    def _plan_next_queue_or_loop_slot(
        self,
        current_queue_item_id: int | None,
        *,
        new_videos_since_last_ad: int | None = None,
    ) -> PlannedSlot | None:
        next_item = self._find_next_queue_item(current_queue_item_id)
        if next_item is not None:
            is_ad = next_item.source == "ad_manual" or next_item.media.media_type == "ad"
            return self._allocate_slot(
                next_item.media,
                is_ad=is_ad,
                queue_item_id=next_item.id,
                new_videos_since_last_ad=0 if is_ad else new_videos_since_last_ad,
                record_last_ad_at=is_ad,
                next_pending_auto_ads=0 if is_ad else None,
            )
        loop_ids = self._prepare_loop_media_ids()
        if not loop_ids:
            return None
        first_media = self.db.get_media_by_id(loop_ids[0])
        if first_media is None or first_media.stage != "cast":
            return None
        is_ad = first_media.media_type == "ad"
        return self._allocate_slot(
            first_media,
            is_ad=is_ad,
            queue_item_id=None,
            new_videos_since_last_ad=0 if is_ad else new_videos_since_last_ad,
            record_last_ad_at=is_ad,
            next_pending_auto_ads=0 if is_ad else None,
            loop_media_ids=loop_ids,
        )

    def _estimated_finish_time(self, current: PlannedSlot) -> datetime:
        base_now = self.ad_injector.now()
        duration = current.media.duration_sec
        if not duration or duration <= 0:
            return base_now
        status = self.chromecast.get_media_status()
        elapsed = status.current_time if status.active_slot_id == current.slot_id else 0.0
        remaining = max(0.0, duration - elapsed)
        return base_now + timedelta(seconds=remaining)

    def _plan_next_slot_after_ad(self, current: PlannedSlot) -> PlannedSlot | None:
        if self._pending_auto_ads_remaining > 0:
            settings = self.db.get_settings()
            state = self.db.get_player_state()
            chosen, new_bag = self.ad_injector.pick_next_ad(
                self.db,
                settings,
                state,
                last_ad_id=current.media.id,
            )
            if chosen is not None:
                return self._allocate_slot(
                    chosen,
                    is_ad=True,
                    queue_item_id=current.queue_item_id,
                    is_auto_ad=True,
                    new_shuffle_bag_json=new_bag,
                    next_pending_auto_ads=self._pending_auto_ads_remaining - 1,
                )
        return self._plan_next_queue_or_loop_slot(current.queue_item_id)

    def _plan_next_slot(self, current: PlannedSlot) -> PlannedSlot | None:
        """Calcula el siguiente `PlannedSlot` sin mutar SQLite ni estado del motor."""
        if current.is_ad:
            return self._plan_next_slot_after_ad(current)

        state = self.db.get_player_state()
        projected_videos = state.videos_since_last_ad + 1
        next_item = self._find_next_queue_item(current.queue_item_id)
        if next_item is not None and next_item.source == "ad_manual":
            return self._allocate_slot(
                next_item.media,
                is_ad=True,
                queue_item_id=next_item.id,
                new_videos_since_last_ad=0,
                record_last_ad_at=True,
                next_pending_auto_ads=0,
            )

        settings = self.db.get_settings()
        projected_state = replace(state, videos_since_last_ad=projected_videos)
        break_count = self.ad_injector.should_trigger_break(
            settings,
            projected_state,
            finished_duration_sec=current.media.duration_sec,
            now=self._estimated_finish_time(current),
        )
        if break_count > 0:
            chosen, new_bag = self.ad_injector.pick_next_ad(
                self.db,
                settings,
                state,
                last_ad_id=self._last_ad_media_id,
            )
            if chosen is not None:
                return self._allocate_slot(
                    chosen,
                    is_ad=True,
                    queue_item_id=current.queue_item_id,
                    is_auto_ad=True,
                    new_videos_since_last_ad=0,
                    record_last_ad_at=True,
                    new_shuffle_bag_json=new_bag,
                    next_pending_auto_ads=break_count - 1,
                )

        return self._plan_next_queue_or_loop_slot(
            current.queue_item_id,
            new_videos_since_last_ad=projected_videos,
        )

    async def _commit_slot_activation(self, slot: PlannedSlot) -> None:
        queue_item_id = slot.queue_item_id
        if slot.loop_media_ids:
            new_queue = self.db.replace_queue_from_media_ids(
                list(slot.loop_media_ids),
                source="playlist",
            )
            queue_item_id = new_queue[0].id if new_queue else None

        updates: dict[str, object] = {
            "current_queue_item_id": queue_item_id,
            "current_media_id": slot.media.id,
            "current_is_ad": slot.is_ad,
        }
        if slot.new_videos_since_last_ad is not None:
            updates["videos_since_last_ad"] = slot.new_videos_since_last_ad
        if slot.record_last_ad_at:
            updates["last_ad_at"] = utc_now_iso()
        if slot.new_shuffle_bag_json is not None:
            updates["shuffle_bag_json"] = slot.new_shuffle_bag_json
        self.db.update_player_state(**updates)  # type: ignore[arg-type]

        if slot.next_pending_auto_ads is not None:
            self._pending_auto_ads_remaining = slot.next_pending_auto_ads

        if slot.is_ad:
            await self._apply_ad_volume_if_needed()
            self._last_ad_media_id = slot.media.id
        else:
            await self._restore_base_volume_if_needed()

        committed = replace(slot, queue_item_id=queue_item_id)
        self._current_slot = committed
        self._slots_by_id[committed.slot_id] = committed

    async def _ensure_next_preloaded(self) -> None:
        if self._current_slot is None:
            return
        next_slot = self._plan_next_slot(self._current_slot)
        if next_slot is None:
            self._preloaded_slot = None
            self._preloaded_cast_item_id = None
            return
        cast_id = await self.chromecast.queue_insert(self._build_cast_queue_item(next_slot))
        self._preloaded_slot = next_slot
        self._preloaded_cast_item_id = cast_id

    async def _launch_media_on_cast(
        self,
        media: MediaFile,
        *,
        is_ad: bool,
        queue_item_id: int | None,
    ) -> None:
        await self._ensure_connected()
        self._clear_slot_tracking()

        current_slot = self._allocate_slot(
            media,
            is_ad=is_ad,
            queue_item_id=queue_item_id,
        )
        await self._commit_slot_activation(current_slot)
        next_slot = self._plan_next_slot(current_slot)

        cast_items = [self._build_cast_queue_item(current_slot)]
        if next_slot is not None:
            cast_items.append(self._build_cast_queue_item(next_slot))

        self._pre_load_session_id = self.chromecast.get_media_status().media_session_id
        self._active_media_session_id = None
        self.fsm_state = PlayerFSMState.LOADING
        await self.chromecast.load_queue(cast_items)

        if next_slot is not None:
            self._preloaded_slot = next_slot
            self._preloaded_cast_item_id = self.chromecast.get_queued_item_ids().get(
                next_slot.slot_id
            )

        post_status = self.chromecast.get_media_status()
        if (
            post_status.media_session_id is not None
            and post_status.media_session_id != self._pre_load_session_id
        ):
            self._active_media_session_id = post_status.media_session_id
        if post_status.player_state in {"PLAYING", "PAUSED"}:
            self.fsm_state = (
                PlayerFSMState.PLAYING
                if post_status.player_state == "PLAYING"
                else PlayerFSMState.PAUSED
            )
        self._notify_ui()

    def _find_next_queue_item(self, current_item_id: int | None) -> QueueItem | None:
        queue = self.db.list_queue()
        if not queue:
            return None
        if current_item_id is None:
            return queue[0]
        for idx, item in enumerate(queue):
            if item.id == current_item_id:
                return queue[idx + 1] if idx + 1 < len(queue) else None
        return queue[0]

    def _reload_looping_playlist(self) -> QueueItem | None:
        state = self.db.get_player_state()
        if state.active_playlist_id is None:
            return None
        playlist = self.db.get_playlist(state.active_playlist_id)
        if playlist is None or not playlist.loop:
            return None
        items = self.db.get_playlist_items(playlist.id)
        media_ids = [it.media_id for it in items if it.media.stage == "cast"]
        if not media_ids:
            return None
        if playlist.shuffle:
            random.shuffle(media_ids)
        new_queue = self.db.replace_queue_from_media_ids(media_ids, source="playlist")
        return new_queue[0] if new_queue else None

    async def _play_auto_ad(self) -> bool:
        settings = self.db.get_settings()
        state = self.db.get_player_state()
        chosen, new_bag_json = self.ad_injector.pick_next_ad(
            self.db,
            settings,
            state,
            last_ad_id=self._last_ad_media_id,
        )
        if chosen is None:
            return False
        self.db.update_player_state(shuffle_bag_json=new_bag_json)
        await self._launch_media_on_cast(
            chosen,
            is_ad=True,
            queue_item_id=state.current_queue_item_id,
        )
        return True

    async def _advance_to_next_queue_item(self) -> None:
        state = self.db.get_player_state()
        next_item = self._find_next_queue_item(state.current_queue_item_id)
        if next_item is None:
            next_item = self._reload_looping_playlist()
        if next_item is None:
            await self._restore_base_volume_if_needed()
            self.fsm_state = PlayerFSMState.STOPPED
            self.db.update_player_state(
                current_queue_item_id=None,
                current_media_id=None,
                current_is_ad=False,
            )
            self._notify_ui()
            return

        is_ad = next_item.source == "ad_manual" or next_item.media.media_type == "ad"
        if is_ad:
            self.db.update_player_state(
                videos_since_last_ad=0,
                last_ad_at=utc_now_iso(),
            )
        await self._launch_media_on_cast(
            next_item.media,
            is_ad=is_ad,
            queue_item_id=next_item.id,
        )

    async def _advance_after_finish(self) -> None:
        self.fsm_state = PlayerFSMState.ADVANCING
        state = self.db.get_player_state()

        if state.current_is_ad:
            if self._pending_auto_ads_remaining > 0:
                self._pending_auto_ads_remaining -= 1
                if await self._play_auto_ad():
                    return
            await self._restore_base_volume_if_needed()
            await self._advance_to_next_queue_item()
            return

        finished_media = self._get_current_media_unsafe()
        new_count = state.videos_since_last_ad + 1
        state = self.db.update_player_state(videos_since_last_ad=new_count)

        next_item = self._find_next_queue_item(state.current_queue_item_id)
        if next_item is not None and next_item.source == "ad_manual":
            self.db.update_player_state(videos_since_last_ad=0, last_ad_at=utc_now_iso())
            await self._launch_media_on_cast(
                next_item.media, is_ad=True, queue_item_id=next_item.id
            )
            return

        break_count = self.ad_injector.should_trigger_break(
            self.db.get_settings(),
            state,
            finished_duration_sec=finished_media.duration_sec if finished_media else None,
        )
        if break_count > 0:
            self.db.update_player_state(videos_since_last_ad=0, last_ad_at=utc_now_iso())
            self._pending_auto_ads_remaining = break_count - 1
            if await self._play_auto_ad():
                return
            self._pending_auto_ads_remaining = 0

        await self._advance_to_next_queue_item()

    def _should_ignore_idle(self, status: MediaPlaybackStatus) -> bool:
        if self.fsm_state == PlayerFSMState.STOPPED:
            return True
        if status.loading_item_id is not None:
            return True
        if (
            self._active_media_session_id is not None
            and status.media_session_id is not None
            and status.media_session_id != self._active_media_session_id
        ):
            return True
        if self.fsm_state == PlayerFSMState.LOADING:
            if (
                status.media_session_id is None
                or status.media_session_id == self._pre_load_session_id
            ):
                return True
        return False

    async def _handle_idle_status(self, status: MediaPlaybackStatus) -> None:
        if self._should_ignore_idle(status):
            return

        reason = (status.idle_reason or "").upper()
        if reason == "FINISHED":
            if (
                status.media_session_id is not None
                and status.media_session_id == self._handled_finished_session_id
            ):
                return
            self._handled_finished_session_id = status.media_session_id
            await self._advance_after_finish()
            return

        if reason == "CANCELLED":
            self._pending_auto_ads_remaining = 0
            self._clear_slot_tracking()
            await self._restore_base_volume_if_needed()
            self.fsm_state = PlayerFSMState.STOPPED
            self._notify_ui()
            return

        if reason in {"ERROR", "INTERRUPTED"}:
            self._consecutive_errors += 1
            self._pending_auto_ads_remaining = 0
            self._clear_slot_tracking()
            await self._restore_base_volume_if_needed()
            if self._consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                self.fsm_state = PlayerFSMState.STOPPED
                self._notify_ui()
                return
            await self._advance_to_next_queue_item()

    async def _handle_native_slot_transition(self, status: MediaPlaybackStatus) -> bool:
        slot_id = status.active_slot_id or extract_slot_id(None, status.content_id)
        if slot_id is None or slot_id not in self._slots_by_id:
            return False
        if self._current_slot is not None and slot_id == self._current_slot.slot_id:
            return False
        new_slot = self._slots_by_id[slot_id]
        self._preloaded_slot = None
        self._preloaded_cast_item_id = None
        self._consecutive_errors = 0
        await self._commit_slot_activation(new_slot)
        await self._ensure_next_preloaded()
        self._notify_ui()
        return True

    def _is_stale_active_session(self, status: MediaPlaybackStatus) -> bool:
        return (
            self._active_media_session_id is not None
            and status.media_session_id is not None
            and status.media_session_id == self._pre_load_session_id
            and self._pre_load_session_id != self._active_media_session_id
        )

    async def process_media_status(self, status: MediaPlaybackStatus) -> None:
        """Procesa de forma serializada un cambio de estado del Chromecast."""
        async with self._lock:
            if status.player_state in {"PLAYING", "PAUSED", "BUFFERING"}:
                if self._is_stale_active_session(status):
                    return
                await self._handle_native_slot_transition(status)
                self._active_media_session_id = status.media_session_id
                if status.player_state == "PLAYING":
                    self._consecutive_errors = 0
                    self.fsm_state = PlayerFSMState.PLAYING
                elif status.player_state == "PAUSED":
                    self.fsm_state = PlayerFSMState.PAUSED
                return
            if status.player_state == "IDLE":
                await self._handle_idle_status(status)

    async def sync_preloaded_next(self) -> None:
        """Sustituye el ítem precargado en Chromecast si cambió la cola o reglas de anuncios."""
        async with self._lock:
            if self.fsm_state not in {PlayerFSMState.PLAYING, PlayerFSMState.PAUSED}:
                return
            if self._current_slot is None:
                return
            desired = self._plan_next_slot(self._current_slot)
            if _same_planned_target(desired, self._preloaded_slot):
                return
            old_cast_id = self._preloaded_cast_item_id
            if old_cast_id is None and self._preloaded_slot is not None:
                old_cast_id = self.chromecast.get_queued_item_ids().get(
                    self._preloaded_slot.slot_id
                )
            if old_cast_id is not None:
                await self.chromecast.queue_remove([old_cast_id])
            self._preloaded_slot = None
            self._preloaded_cast_item_id = None
            if desired is not None:
                cast_id = await self.chromecast.queue_insert(self._build_cast_queue_item(desired))
                self._preloaded_slot = desired
                self._preloaded_cast_item_id = cast_id

    # ------------------------------------------------------------------
    # Acciones públicas invocadas desde rutas HTTP / Datastar
    # ------------------------------------------------------------------

    async def play_media_now(self, media_id: int) -> MediaFile:
        async with self._lock:
            media = self._require_cast_media(media_id)
            self._pending_auto_ads_remaining = 0
            self._handled_finished_session_id = None
            self._consecutive_errors = 0
            state = self.db.get_player_state()
            is_ad = media.media_type == "ad"
            await self._launch_media_on_cast(
                media,
                is_ad=is_ad,
                queue_item_id=state.current_queue_item_id,
            )
            return media

    async def activate_playlist(self, playlist_id: int) -> list[QueueItem]:
        async with self._lock:
            playlist = self.db.get_playlist(playlist_id)
            if playlist is None:
                raise LookupError("Playlist no encontrada")
            items = self.db.get_playlist_items(playlist_id)
            media_ids = [it.media_id for it in items if it.media.stage == "cast"]
            if not media_ids:
                raise ValueError("La playlist no contiene vídeos listos en cast/")
            if playlist.shuffle:
                random.shuffle(media_ids)

            queue = self.db.replace_queue_from_media_ids(media_ids, source="playlist")
            self.db.update_player_state(active_playlist_id=playlist.id)
            self._pending_auto_ads_remaining = 0
            self._handled_finished_session_id = None
            first = queue[0]
            await self._launch_media_on_cast(
                first.media,
                is_ad=first.media.media_type == "ad",
                queue_item_id=first.id,
            )
            return queue

    def enqueue_media(self, media_id: int) -> QueueItem:
        media = self._require_cast_media(media_id)
        item = self.db.enqueue_media(media.id, source="manual")
        self.request_preload_sync()
        self._notify_ui()
        return item

    def inject_ad_now(self, ad_media_id: int | None = None) -> QueueItem:
        """Inserta un anuncio en la siguiente posición sin cortar el vídeo actual."""
        state = self.db.get_player_state()
        if ad_media_id is not None:
            chosen = self._require_cast_media(ad_media_id)
            if chosen.media_type != "ad":
                raise ValueError("El elemento seleccionado no es un anuncio")
        else:
            chosen_opt, new_bag = self.ad_injector.pick_next_ad(
                self.db,
                self.db.get_settings(),
                state,
                last_ad_id=self._last_ad_media_id,
            )
            if chosen_opt is None:
                raise ValueError("No hay anuncios activos en media/anuncios/cast/")
            chosen = chosen_opt
            self.db.update_player_state(shuffle_bag_json=new_bag)

        item = self.db.insert_queue_after(
            state.current_queue_item_id,
            chosen.id,
            source="ad_manual",
        )
        self.request_preload_sync()
        self._notify_ui()
        return item

    def _can_skip_via_native_queue(self) -> bool:
        preloaded = self._preloaded_slot
        if preloaded is None or preloaded.is_auto_ad:
            return False
        state = self.db.get_player_state()
        next_item = self._find_next_queue_item(state.current_queue_item_id)
        if next_item is not None:
            return (
                preloaded.queue_item_id == next_item.id and preloaded.media.id == next_item.media.id
            )
        return bool(preloaded.loop_media_ids)

    async def skip_next(self) -> None:
        async with self._lock:
            self._pending_auto_ads_remaining = 0
            self._handled_finished_session_id = None
            if self._can_skip_via_native_queue() and self._preloaded_slot is not None:
                target_slot = self._preloaded_slot
                if await self.chromecast.queue_next():
                    self._preloaded_slot = None
                    self._preloaded_cast_item_id = None
                    await self._commit_slot_activation(target_slot)
                    await self._ensure_next_preloaded()
                    self._notify_ui()
                    return
            await self._restore_base_volume_if_needed()
            await self._advance_to_next_queue_item()

    def _resolve_resume_queue_item(self) -> QueueItem | None:
        queue = [it for it in self.db.list_queue() if it.media.stage == "cast"]
        if not queue:
            return None
        current_id = self.db.get_player_state().current_queue_item_id
        if current_id is not None:
            for item in queue:
                if item.id == current_id:
                    return item
        return queue[0]

    async def _launch_queue_item(self, item: QueueItem) -> QueueItem:
        if item.media.stage != "cast":
            raise PermissionError("No se pueden reproducir ni encolar archivos en raw/")
        self._pending_auto_ads_remaining = 0
        self._handled_finished_session_id = None
        self._consecutive_errors = 0
        is_ad = item.source == "ad_manual" or item.media.media_type == "ad"
        if is_ad:
            self.db.update_player_state(videos_since_last_ad=0, last_ad_at=utc_now_iso())
        await self._launch_media_on_cast(
            item.media,
            is_ad=is_ad,
            queue_item_id=item.id,
        )
        return item

    async def play_queue_item(self, item_id: int) -> QueueItem:
        async with self._lock:
            item = next((it for it in self.db.list_queue() if it.id == item_id), None)
            if item is None:
                raise LookupError("Elemento no encontrado en la cola")
            return await self._launch_queue_item(item)

    async def toggle_pause(self) -> None:
        async with self._lock:
            state = self.chromecast.get_media_status().player_state
            if state == "PLAYING":
                await self.chromecast.pause()
                self.fsm_state = PlayerFSMState.PAUSED
                self._notify_ui()
            elif state == "PAUSED":
                await self.chromecast.play()
                self.fsm_state = PlayerFSMState.PLAYING
                self._notify_ui()
            elif state in {"IDLE", "UNKNOWN"}:
                target = self._resolve_resume_queue_item()
                if target is not None:
                    await self._launch_queue_item(target)
                else:
                    self._notify_ui()
            else:
                self._notify_ui()

    async def stop(self) -> None:
        async with self._lock:
            self._pending_auto_ads_remaining = 0
            self._clear_slot_tracking()
            await self.chromecast.stop()
            await self._restore_base_volume_if_needed()
            self.fsm_state = PlayerFSMState.STOPPED
            self._notify_ui()

    async def seek(self, position: float) -> None:
        await self.chromecast.seek(position)

    async def seek_delta(self, delta: float) -> None:
        status = self.chromecast.get_media_status()
        await self.chromecast.seek(status.current_time + delta)

    async def set_volume(self, level: float) -> float:
        actual = await self.chromecast.set_volume(level)
        if not self._ad_volume_active:
            self.db.update_player_state(base_volume=_clamp_volume(actual))
        return actual

    async def step_volume(self, delta_pct: int) -> float:
        current = self.chromecast.get_media_status().volume_level
        return await self.set_volume(current + (delta_pct / 100.0))

    async def toggle_mute(self) -> bool:
        muted = self.chromecast.get_media_status().volume_muted
        return await self.chromecast.set_volume_muted(not muted)

    def remove_queue_item(self, item_id: int) -> bool:
        removed = self.db.remove_queue_item(item_id)
        if removed:
            self.request_preload_sync()
            self._notify_ui()
        return removed

    def move_queue_item(self, item_id: int, direction: int) -> bool:
        moved = self.db.move_queue_item(item_id, direction)
        if moved:
            self.request_preload_sync()
            self._notify_ui()
        return moved

    def move_queue_item_next(self, item_id: int) -> bool:
        state = self.db.get_player_state()
        if item_id == state.current_queue_item_id:
            return False
        moved = self.db.move_queue_item_after(item_id, state.current_queue_item_id)
        if moved:
            self.request_preload_sync()
            self._notify_ui()
        return moved

    def shuffle_queue(self) -> list[QueueItem]:
        state = self.db.get_player_state()
        items = self.db.shuffle_queue_after(state.current_queue_item_id)
        self.request_preload_sync()
        self._notify_ui()
        return items

    def clear_queue(self) -> int:
        state = self.db.get_player_state()
        keep = (
            state.current_queue_item_id
            if self.fsm_state in {PlayerFSMState.PLAYING, PlayerFSMState.PAUSED}
            else None
        )
        count = self.db.clear_queue(keep_item_id=keep)
        if keep is None:
            self.db.update_player_state(active_playlist_id=None, current_queue_item_id=None)
        self.request_preload_sync()
        self._notify_ui()
        return count

    # ------------------------------------------------------------------
    # Bucle de fondo independiente del navegador
    # ------------------------------------------------------------------

    async def _drain_status_events(self) -> None:
        while not self._pending_status_queue.empty():
            try:
                status = self._pending_status_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            await self.process_media_status(status)

    def _has_active_player_subscribers(self) -> bool:
        return (
            self.event_bus.subscriber_count(channel="desktop", view="panel") > 0
            or self.event_bus.subscriber_count(channel="mobile", view="player") > 0
        )

    async def _heartbeat_tick(self) -> None:
        status = self.chromecast.get_media_status()
        if status.player_state == "IDLE" and self.fsm_state in {
            PlayerFSMState.PLAYING,
            PlayerFSMState.PAUSED,
            PlayerFSMState.LOADING,
        }:
            await self.process_media_status(status)
        if self._has_active_player_subscribers() and status.player_state in {"PLAYING", "PAUSED"}:
            self._notify_signals()

    async def _run_loop(self) -> None:
        self._last_heartbeat_at = time.monotonic()
        while True:
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake_event.wait(), timeout=1.0)
            self._wake_event.clear()
            await self._drain_status_events()
            if self._needs_preload_sync:
                self._needs_preload_sync = False
                await self.sync_preloaded_next()
            now = time.monotonic()
            if now - self._last_heartbeat_at >= 1.0:
                self._last_heartbeat_at = now
                await self._heartbeat_tick()

    def start_loop(self) -> None:
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._run_loop())

    async def stop_loop(self) -> None:
        await self.cancel_saved_reconnect()
        if self._loop_task is not None:
            self._loop_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._loop_task
            self._loop_task = None
