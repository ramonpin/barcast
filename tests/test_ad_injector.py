"""Tests unitarios del motor de anuncios (`AdInjector`, horario, cooldown y bolsa barajada)."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.database import DEFAULT_SETTINGS, Database
from app.player import (
    AdInjector,
    is_within_schedule,
    project_upcoming_ads,
)


def _insert_ad(db: Database, tmp_path: Path, name: str, *, priority: int = 2, active: bool = True):
    return db.upsert_media(
        title=name,
        filepath=str(tmp_path / f"{name}.mp4"),
        stage="cast",
        media_type="ad",
        file_size=100,
        file_mtime=1.0,
        duration_sec=20.0,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready",
        ad_priority=priority,
        active=active,
    )


def _insert_video(db: Database, tmp_path: Path, name: str, duration: float = 180.0):
    return db.upsert_media(
        title=name,
        filepath=str(tmp_path / f"{name}.mp4"),
        stage="cast",
        media_type="video",
        file_size=100,
        file_mtime=1.0,
        duration_sec=duration,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=True,
        format_status="ready",
    )


def test_schedule_normal_and_midnight_crossover() -> None:
    normal = {
        **DEFAULT_SETTINGS,
        "ads_schedule_enabled": "1",
        "ads_schedule_start": "10:00",
        "ads_schedule_end": "22:00",
    }
    assert is_within_schedule(normal, datetime(2026, 12, 29, 9, 59, tzinfo=UTC)) is False
    assert is_within_schedule(normal, datetime(2026, 12, 29, 10, 0, tzinfo=UTC)) is True
    assert is_within_schedule(normal, datetime(2026, 12, 29, 22, 0, tzinfo=UTC)) is True
    assert is_within_schedule(normal, datetime(2026, 12, 29, 22, 1, tzinfo=UTC)) is False

    overnight = {
        **DEFAULT_SETTINGS,
        "ads_schedule_enabled": "1",
        "ads_schedule_start": "18:00",
        "ads_schedule_end": "02:30",
    }
    assert is_within_schedule(overnight, datetime(2026, 12, 29, 17, 59, tzinfo=UTC)) is False
    assert is_within_schedule(overnight, datetime(2026, 12, 29, 18, 0, tzinfo=UTC)) is True
    assert is_within_schedule(overnight, datetime(2026, 12, 30, 0, 15, tzinfo=UTC)) is True
    assert is_within_schedule(overnight, datetime(2026, 12, 30, 2, 30, tzinfo=UTC)) is True
    assert is_within_schedule(overnight, datetime(2026, 12, 30, 2, 31, tzinfo=UTC)) is False


def test_four_exclusive_modes_cooldown_and_short_videos(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    now = datetime(2026, 12, 29, 20, 0, tzinfo=UTC)
    injector = AdInjector(clock=lambda: now, rng=random.Random(42))

    # every_n + ads_count_per_break=2
    s_every = {
        **DEFAULT_SETTINGS,
        "ads_enabled": "1",
        "ads_mode": "every_n",
        "ads_every_n": "2",
        "ads_count_per_break": "2",
    }
    st = db.update_player_state(videos_since_last_ad=1)
    assert injector.should_trigger_break(s_every, st, finished_duration_sec=180.0) == 0
    st = db.update_player_state(videos_since_last_ad=2)
    assert injector.should_trigger_break(s_every, st, finished_duration_sec=180.0) == 2

    # Vídeos cortos posponen el disparo
    assert injector.should_trigger_break(s_every, st, finished_duration_sec=60.0) == 0

    # Interruptor maestro desactivado
    assert (
        injector.should_trigger_break(
            {**s_every, "ads_enabled": "0"}, st, finished_duration_sec=180.0
        )
        == 0
    )

    # manual_only nunca dispara automático
    assert (
        injector.should_trigger_break(
            {**s_every, "ads_mode": "manual_only"}, st, finished_duration_sec=180.0
        )
        == 0
    )

    # interval_min
    s_interval = {**DEFAULT_SETTINGS, "ads_mode": "interval_min", "ads_interval_min": "15"}
    st_old = db.update_player_state(last_ad_at=(now - timedelta(minutes=16)).isoformat())
    st_recent = db.update_player_state(last_ad_at=(now - timedelta(minutes=5)).isoformat())
    assert injector.should_trigger_break(s_interval, st_old, finished_duration_sec=180.0) == 1
    assert injector.should_trigger_break(s_interval, st_recent, finished_duration_sec=180.0) == 0

    # Cooldown por minutos y vídeos
    s_cool = {
        **s_every,
        "ads_cooldown_min": "10",
        "ads_cooldown_videos": "3",
    }
    st_cool = db.update_player_state(
        videos_since_last_ad=2,
        last_ad_at=(now - timedelta(minutes=20)).isoformat(),
    )
    assert injector.should_trigger_break(s_cool, st_cool, finished_duration_sec=180.0) == 0

    # Probabilidad 100 % vs 0 %
    assert (
        injector.should_trigger_break(
            {**DEFAULT_SETTINGS, "ads_mode": "probability", "ads_probability": "100"},
            st,
            finished_duration_sec=180.0,
        )
        == 1
    )
    assert (
        injector.should_trigger_break(
            {**DEFAULT_SETTINGS, "ads_mode": "probability", "ads_probability": "0"},
            st,
            finished_duration_sec=180.0,
        )
        == 0
    )


def test_weighted_shuffle_bag_no_consecutive_repeat_and_projection(tmp_path: Path) -> None:
    db = Database(tmp_path / "barcast.db")
    db.init_schema()
    ad_high = _insert_ad(db, tmp_path, "Alta", priority=3)
    ad_low = _insert_ad(db, tmp_path, "Baja", priority=1)
    _insert_ad(db, tmp_path, "Inactiva", priority=3, active=False)

    injector = AdInjector(rng=random.Random(7))
    settings = {**DEFAULT_SETTINGS, "ads_shuffle_bag": "1"}

    picks: list[int] = []
    last_id: int | None = None
    for _ in range(4):
        state = db.get_player_state()
        chosen, new_bag = injector.pick_next_ad(db, settings, state, last_ad_id=last_id)
        assert chosen is not None
        assert chosen.title != "Inactiva"
        picks.append(chosen.id)
        last_id = chosen.id
        db.update_player_state(shuffle_bag_json=new_bag)

    # Ciclo ponderado (3x Alta + 1x Baja = 4 entradas) se agota en 4 selecciones
    assert picks.count(ad_high.id) == 3
    assert picks.count(ad_low.id) == 1
    assert json.loads(db.get_player_state().shuffle_bag_json) == []

    # Con pesos iguales (1, 1, 1) nunca repite consecutivo ni siquiera entre ciclos
    db.update_media_ad_options(ad_high.id, ad_priority=1)
    _insert_ad(db, tmp_path, "Tercera", priority=1)
    db.update_player_state(shuffle_bag_json="[]")
    eq_last: int | None = None
    for _ in range(12):
        state = db.get_player_state()
        chosen, new_bag = injector.pick_next_ad(db, settings, state, last_ad_id=eq_last)
        assert chosen is not None
        assert chosen.id != eq_last
        eq_last = chosen.id
        db.update_player_state(shuffle_bag_json=new_bag)

    # Proyección determinista en cola para every_n
    v1 = _insert_video(db, tmp_path, "V1")
    v2 = _insert_video(db, tmp_path, "V2")
    v3 = _insert_video(db, tmp_path, "V3")
    v4 = _insert_video(db, tmp_path, "V4")
    queue = db.replace_queue_from_media_ids([v1.id, v2.id, v3.id, v4.id])
    state = db.update_player_state(videos_since_last_ad=0)
    proj = project_upcoming_ads(
        queue,
        queue[0].id,
        {**DEFAULT_SETTINGS, "ads_mode": "every_n", "ads_every_n": "2", "ads_count_per_break": "2"},
        state,
        active_ads_count=2,
    )
    assert proj == {queue[1].id: 2, queue[3].id: 2}
