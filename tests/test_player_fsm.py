"""Tests de la máquina de estados (`PlayerEngine`), `media_session_id` y volumen en anuncios."""

from __future__ import annotations

import asyncio
import random
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.chromecast import CastQueueItem, MediaPlaybackStatus, MockChromecastController
from app.database import Database
from app.events import EventBus
from app.player import AdInjector, PlayerEngine, PlayerFSMState


def _seed_media(db: Database, tmp_path: Path, name: str, *, media_type: str = "video"):
    return db.upsert_media(
        title=name,
        filepath=str(tmp_path / f"{name}.mp4"),
        stage="cast",
        media_type=media_type,
        file_size=100,
        file_mtime=1.0,
        duration_sec=180.0 if media_type == "video" else 20.0,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready",
    )


async def test_fsm_session_tracking_ad_injection_and_volume_restore(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings(
        {
            "ads_enabled": "1",
            "ads_mode": "every_n",
            "ads_every_n": "1",
            "ads_count_per_break": "1",
            "ads_volume_adjust_enabled": "1",
            "ads_volume_delta_pct": "-12",
            "ads_skip_short_videos_enabled": "0",
            "server_advertise_host": "127.0.0.1",
        }
    )

    v1 = _seed_media(db, tmp_path, "Video1")
    v2 = _seed_media(db, tmp_path, "Video2")
    ad1 = _seed_media(db, tmp_path, "Promo1", media_type="ad")

    pl = db.create_playlist("Principal", loop=True)
    db.add_playlist_item(pl.id, v1.id)
    db.add_playlist_item(pl.id, v2.id)

    cast = MockChromecastController()
    await cast.connect()
    await cast.set_volume(0.80)
    bus = EventBus()
    engine = PlayerEngine(
        db,
        cast,
        bus,
        ad_injector=AdInjector(
            clock=lambda: datetime(2026, 12, 29, 20, 0, tzinfo=UTC),
            rng=random.Random(1),
        ),
    )

    await engine.activate_playlist(pl.id)
    assert engine.fsm_state == PlayerFSMState.PLAYING
    first_sid = cast.get_media_status().media_session_id
    assert db.get_player_state().current_media_id == v1.id

    # Ignora IDLE transitorio durante LOADING con session_id previo
    engine.fsm_state = PlayerFSMState.LOADING
    engine._pre_load_session_id = first_sid
    await engine.process_media_status(
        MediaPlaybackStatus(player_state="IDLE", idle_reason="FINISHED", media_session_id=first_sid)
    )
    assert db.get_player_state().current_media_id == v1.id

    # Al terminar Video1 debe disparar el anuncio con volumen atenuado (-12 %)
    engine.fsm_state = PlayerFSMState.PLAYING
    await engine.process_media_status(
        MediaPlaybackStatus(player_state="IDLE", idle_reason="FINISHED", media_session_id=first_sid)
    )
    assert db.get_player_state().current_media_id == ad1.id
    assert db.get_player_state().current_is_ad is True
    assert round(cast.get_media_status().volume_level, 2) == 0.68

    # Doble FINISHED del mismo session_id no debe volver a avanzar
    ad_sid = cast.get_media_status().media_session_id
    await engine.process_media_status(
        MediaPlaybackStatus(player_state="IDLE", idle_reason="FINISHED", media_session_id=ad_sid)
    )
    assert db.get_player_state().current_media_id == v2.id
    assert round(cast.get_media_status().volume_level, 2) == 0.80

    # Duplicado sobre ad_sid se ignora
    await engine.process_media_status(
        MediaPlaybackStatus(player_state="IDLE", idle_reason="FINISHED", media_session_id=ad_sid)
    )
    assert db.get_player_state().current_media_id == v2.id

    # Inyección manual se coloca justo detrás del vídeo actual sin cortarlo
    injected = engine.inject_ad_now(ad1.id)
    assert injected.source == "ad_manual"
    assert db.get_player_state().current_media_id == v2.id
    queue = db.list_queue()
    assert queue[2].source == "ad_manual"

    # Saltar al anuncio manual atenúa volumen; stop() lo restaura exactamente
    await engine.skip_next()
    assert db.get_player_state().current_is_ad is True
    assert round(cast.get_media_status().volume_level, 2) == 0.68
    await engine.stop()
    assert engine.fsm_state == PlayerFSMState.STOPPED
    assert round(cast.get_media_status().volume_level, 2) == 0.80


async def test_fsm_cancelled_and_three_consecutive_errors_stop(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings({"ads_enabled": "0", "server_advertise_host": "127.0.0.1"})

    videos = [_seed_media(db, tmp_path, f"V{i}") for i in range(5)]
    db.replace_queue_from_media_ids([v.id for v in videos])

    cast = MockChromecastController()
    await cast.connect()
    engine = PlayerEngine(db, cast, EventBus())

    await engine.play_media_now(videos[0].id)
    sid = cast.get_media_status().media_session_id

    # CANCELLED detiene sin avanzar
    await engine.process_media_status(
        MediaPlaybackStatus(player_state="IDLE", idle_reason="CANCELLED", media_session_id=sid)
    )
    assert engine.fsm_state == PlayerFSMState.STOPPED

    # 3 errores consecutivos detienen el motor
    await engine.play_media_now(videos[0].id)
    for _ in range(3):
        engine.fsm_state = PlayerFSMState.PLAYING
        await engine.process_media_status(
            MediaPlaybackStatus(
                player_state="IDLE",
                idle_reason="ERROR",
                media_session_id=cast.get_media_status().media_session_id,
            )
        )
    assert engine.fsm_state == PlayerFSMState.STOPPED


async def test_playlist_loop_reloads_queue(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings({"ads_enabled": "0", "server_advertise_host": "127.0.0.1"})

    v1 = _seed_media(db, tmp_path, "Loop1")
    pl = db.create_playlist("Bucle", loop=True)
    db.add_playlist_item(pl.id, v1.id)

    cast = MockChromecastController()
    await cast.connect()
    engine = PlayerEngine(db, cast, EventBus())

    await engine.activate_playlist(pl.id)
    sid1 = cast.get_media_status().media_session_id
    await engine.process_media_status(
        MediaPlaybackStatus(player_state="IDLE", idle_reason="FINISHED", media_session_id=sid1)
    )
    assert engine.fsm_state == PlayerFSMState.PLAYING
    assert db.get_player_state().current_media_id == v1.id
    assert cast.get_media_status().media_session_id != sid1


class _RecordingMockCast(MockChromecastController):
    """Subclase de `MockChromecastController` que registra llamadas de cola nativa."""

    def __init__(self) -> None:
        super().__init__()
        self.load_queue_calls: list[list[CastQueueItem]] = []
        self.insert_calls: list[CastQueueItem] = []
        self.remove_calls: list[list[int]] = []

    async def load_queue(self, items: list[CastQueueItem]) -> None:
        self.load_queue_calls.append(list(items))
        await super().load_queue(items)

    async def queue_insert(self, item: CastQueueItem) -> int | None:
        self.insert_calls.append(item)
        return await super().queue_insert(item)

    async def queue_remove(self, item_ids: list[int]) -> None:
        self.remove_calls.append(list(item_ids))
        await super().queue_remove(item_ids)


async def test_native_queue_continuous_ad_playback_and_volume(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings(
        {
            "ads_enabled": "1",
            "ads_mode": "every_n",
            "ads_every_n": "1",
            "ads_count_per_break": "1",
            "ads_volume_adjust_enabled": "1",
            "ads_volume_delta_pct": "-12",
            "ads_skip_short_videos_enabled": "0",
            "server_advertise_host": "127.0.0.1",
        }
    )

    v1 = _seed_media(db, tmp_path, "Video1")
    v2 = _seed_media(db, tmp_path, "Video2")
    ad1 = _seed_media(db, tmp_path, "Promo1", media_type="ad")

    pl = db.create_playlist("Continua", loop=False)
    db.add_playlist_item(pl.id, v1.id)
    db.add_playlist_item(pl.id, v2.id)

    cast = _RecordingMockCast()
    await cast.connect()
    await cast.set_volume(0.80)
    seen_states: list[str] = []
    cast.add_media_listener(lambda st: seen_states.append(st.player_state))

    engine = PlayerEngine(
        db,
        cast,
        EventBus(),
        ad_injector=AdInjector(
            clock=lambda: datetime(2026, 12, 29, 20, 0, tzinfo=UTC),
            rng=random.Random(1),
        ),
    )

    await engine.activate_playlist(pl.id)
    sid = cast.get_media_status().media_session_id
    # Precarga inicial de 2 ítems: Video1 + Promo1, sin mutar SQLite para Promo1 aún
    assert len(cast.load_queue_calls) == 1
    assert len(cast.load_queue_calls[0]) == 2
    assert f"/stream/{v1.id}?" in cast.load_queue_calls[0][0].url
    assert f"/stream/{ad1.id}?" in cast.load_queue_calls[0][1].url
    assert db.get_player_state().videos_since_last_ad == 0
    assert db.get_player_state().last_ad_at is None
    assert db.get_player_state().current_is_ad is False
    seen_states.clear()

    # Avance nativo Video1 -> Promo1 sin IDLE y en la misma sesión Cast
    assert cast.simulate_queue_advance() is True
    await engine.process_media_status(cast.get_media_status())
    assert cast.get_media_status().media_session_id == sid
    assert db.get_player_state().current_media_id == ad1.id
    assert db.get_player_state().current_is_ad is True
    assert round(cast.get_media_status().volume_level, 2) == 0.68
    assert f"/stream/{v2.id}?" in cast.insert_calls[-1].url

    # Avance nativo Promo1 -> Video2 sin IDLE y restaurando volumen base
    assert cast.simulate_queue_advance() is True
    await engine.process_media_status(cast.get_media_status())
    assert cast.get_media_status().media_session_id == sid
    assert db.get_player_state().current_media_id == v2.id
    assert db.get_player_state().current_is_ad is False
    assert round(cast.get_media_status().volume_level, 2) == 0.80
    assert "IDLE" not in seen_states


async def test_hot_sync_replaces_preloaded_item_on_queue_and_ad_changes(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings(
        {
            "ads_enabled": "0",
            "server_advertise_host": "127.0.0.1",
        }
    )

    v1 = _seed_media(db, tmp_path, "V1")
    v2 = _seed_media(db, tmp_path, "V2")
    v3 = _seed_media(db, tmp_path, "V3")
    ad1 = _seed_media(db, tmp_path, "AdManual", media_type="ad")
    pl = db.create_playlist("Sync", loop=False)
    for vid in (v1, v2, v3):
        db.add_playlist_item(pl.id, vid.id)

    cast = _RecordingMockCast()
    await cast.connect()
    engine = PlayerEngine(db, cast, EventBus())
    await engine.activate_playlist(pl.id)
    assert f"/stream/{v2.id}?" in cast.load_queue_calls[0][1].url

    # Inyectar anuncio manual sustituye V2 por AdManual sin cortar V1
    engine.inject_ad_now(ad1.id)
    await engine.sync_preloaded_next()
    assert len(cast.remove_calls) == 1
    assert f"/stream/{ad1.id}?" in cast.insert_calls[-1].url
    assert db.get_player_state().current_media_id == v1.id

    # Desactivar anuncio eliminándolo de la cola restaura V2 precargado
    manual_item = next(it for it in db.list_queue() if it.source == "ad_manual")
    engine.remove_queue_item(manual_item.id)
    await engine.sync_preloaded_next()
    assert len(cast.remove_calls) == 2
    assert f"/stream/{v2.id}?" in cast.insert_calls[-1].url

    # Activar anuncios automáticos every_n=1 también actualiza la precarga en caliente
    db.set_settings(
        {
            "ads_enabled": "1",
            "ads_mode": "every_n",
            "ads_every_n": "1",
            "ads_skip_short_videos_enabled": "0",
        }
    )
    await engine.sync_preloaded_next()
    assert len(cast.remove_calls) == 3
    assert f"/stream/{ad1.id}?" in cast.insert_calls[-1].url


async def test_single_video_loop_and_reactive_run_loop_latency(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings({"ads_enabled": "0", "server_advertise_host": "127.0.0.1"})

    v1 = _seed_media(db, tmp_path, "SoloLoop")
    pl = db.create_playlist("Solo", loop=True)
    db.add_playlist_item(pl.id, v1.id)

    cast = _RecordingMockCast()
    await cast.connect()
    engine = PlayerEngine(db, cast, EventBus())
    cast.add_media_listener(engine.queue_media_status)

    engine.start_loop()
    try:
        await engine.activate_playlist(pl.id)
        sid = cast.get_media_status().media_session_id
        assert len(cast.load_queue_calls[0]) == 2
        first_slot = cast.load_queue_calls[0][0].slot_id
        second_slot = cast.load_queue_calls[0][1].slot_id
        assert first_slot != second_slot

        t0 = time.monotonic()
        assert cast.simulate_queue_advance() is True
        while engine._current_slot is None or engine._current_slot.slot_id != second_slot:
            await asyncio.sleep(0.01)
            if time.monotonic() - t0 > 0.5:
                raise AssertionError(
                    "El bucle reactivo tardó más de 0.5 s en procesar la transición"
                )
        elapsed = time.monotonic() - t0

        assert elapsed < 0.25
        assert cast.get_media_status().media_session_id == sid
        assert db.get_player_state().current_media_id == v1.id
    finally:
        await engine.stop_loop()


async def test_ignores_intermediate_loading_idle_and_stale_interrupted(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings(
        {
            "ads_enabled": "1",
            "ads_mode": "every_n",
            "ads_every_n": "1",
            "ads_skip_short_videos_enabled": "0",
            "server_advertise_host": "127.0.0.1",
        }
    )

    v1 = _seed_media(db, tmp_path, "V1")
    v2 = _seed_media(db, tmp_path, "V2")
    ad1 = _seed_media(db, tmp_path, "Ad1", media_type="ad")
    pl = db.create_playlist("Regresion", loop=True)
    db.add_playlist_item(pl.id, v1.id)
    db.add_playlist_item(pl.id, v2.id)

    cast = _RecordingMockCast()
    await cast.connect()
    engine = PlayerEngine(db, cast, EventBus())
    await engine.activate_playlist(pl.id)
    sid = cast.get_media_status().media_session_id
    assert len(cast.load_queue_calls) == 1

    # IDLE/FINISHED con loading_item_id != None NO debe disparar otro QUEUE_LOAD.
    await engine.process_media_status(
        MediaPlaybackStatus(
            player_state="IDLE",
            idle_reason="FINISHED",
            media_session_id=sid,
            current_item_id=1,
            active_slot_id=1,
            loading_item_id=2,
        )
    )
    assert len(cast.load_queue_calls) == 1
    assert db.get_player_state().current_media_id == v1.id

    # Llega PLAYING de slot=2 -> transición limpia a Ad1 y precarga V2.
    await engine.process_media_status(
        MediaPlaybackStatus(
            player_state="PLAYING",
            media_session_id=sid,
            current_item_id=2,
            active_slot_id=2,
            content_id=cast.load_queue_calls[0][1].url,
        )
    )
    assert len(cast.load_queue_calls) == 1
    assert db.get_player_state().current_media_id == ad1.id
    assert f"/stream/{v2.id}?" in cast.insert_calls[-1].url

    # IDLE/INTERRUPTED tardío de una sesión anterior reemplazada se ignora.
    old_sid = (sid or 0) - 1
    await engine.process_media_status(
        MediaPlaybackStatus(
            player_state="IDLE",
            idle_reason="INTERRUPTED",
            media_session_id=old_sid,
        )
    )
    assert len(cast.load_queue_calls) == 1
    assert db.get_player_state().current_media_id == ad1.id

    # BUFFERING no debe resetear el contador de errores consecutivos.
    for _ in range(3):
        active_sid = cast.get_media_status().media_session_id
        await engine.process_media_status(
            MediaPlaybackStatus(player_state="BUFFERING", media_session_id=active_sid)
        )
        await engine.process_media_status(
            MediaPlaybackStatus(
                player_state="IDLE",
                idle_reason="ERROR",
                media_session_id=active_sid,
            )
        )
    assert engine.fsm_state == PlayerFSMState.STOPPED


async def test_toggle_pause_resumes_loaded_queue_from_idle(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings({"ads_enabled": "0", "server_advertise_host": "127.0.0.1"})

    cast = _RecordingMockCast()
    await cast.connect()
    engine = PlayerEngine(db, cast, EventBus())

    # Cola vacía en IDLE no hace nada
    await engine.toggle_pause()
    assert engine.fsm_state == PlayerFSMState.STOPPED

    v1 = _seed_media(db, tmp_path, "V1")
    v2 = _seed_media(db, tmp_path, "V2")
    v3 = _seed_media(db, tmp_path, "V3")
    queue = db.replace_queue_from_media_ids([v1.id, v2.id, v3.id])
    q1, q2, _ = queue

    # Sin current_queue_item_id arranca desde el primer ítem y precarga el segundo
    await engine.toggle_pause()
    assert engine.fsm_state == PlayerFSMState.PLAYING
    assert cast.get_media_status().player_state == "PLAYING"
    assert db.get_player_state().current_queue_item_id == q1.id
    assert f"/stream/{v1.id}?" in cast.load_queue_calls[-1][0].url
    assert f"/stream/{v2.id}?" in cast.load_queue_calls[-1][1].url

    # Avanzar a V2, detener y reanudar -> retoma en V2 y precarga V3
    await engine.skip_next()
    assert db.get_player_state().current_queue_item_id == q2.id
    await engine.stop()
    assert engine.fsm_state == PlayerFSMState.STOPPED
    assert cast.get_media_status().player_state == "IDLE"

    await engine.toggle_pause()
    assert engine.fsm_state == PlayerFSMState.PLAYING
    assert cast.get_media_status().player_state == "PLAYING"
    assert db.get_player_state().current_queue_item_id == q2.id
    assert f"/stream/{v2.id}?" in cast.load_queue_calls[-1][0].url
    assert f"/stream/{v3.id}?" in cast.load_queue_calls[-1][1].url


async def test_play_queue_item_starts_at_selected_entry(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    db.set_settings({"ads_enabled": "0", "server_advertise_host": "127.0.0.1"})

    v1 = _seed_media(db, tmp_path, "V1")
    v2 = _seed_media(db, tmp_path, "V2")
    v3 = _seed_media(db, tmp_path, "V3")
    _, q2, _ = db.replace_queue_from_media_ids([v1.id, v2.id, v3.id])

    cast = _RecordingMockCast()
    await cast.connect()
    engine = PlayerEngine(db, cast, EventBus())

    played = await engine.play_queue_item(q2.id)
    assert played.id == q2.id
    assert engine.fsm_state == PlayerFSMState.PLAYING
    assert db.get_player_state().current_queue_item_id == q2.id
    assert f"/stream/{v2.id}?" in cast.load_queue_calls[-1][0].url
    assert f"/stream/{v3.id}?" in cast.load_queue_calls[-1][1].url

    with pytest.raises(LookupError):
        await engine.play_queue_item(9999)
