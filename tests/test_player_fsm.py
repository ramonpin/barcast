"""Tests de la máquina de estados (`PlayerEngine`), `media_session_id` y volumen en anuncios."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from pathlib import Path

from app.chromecast import MediaPlaybackStatus, MockChromecastController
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
    for attempt in range(3):
        engine.fsm_state = PlayerFSMState.PLAYING
        await engine.process_media_status(
            MediaPlaybackStatus(
                player_state="IDLE",
                idle_reason="ERROR",
                media_session_id=100 + attempt,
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
