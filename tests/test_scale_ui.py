"""Tests de escala (300 vídeos, 20 anuncios, 5 raw/) — Fase 1."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.requests import Request

from app.broadcast import broadcast_player_signals
from app.chromecast import MockChromecastController
from app.database import Database, MediaFile
from app.events import EventBus
from app.main import create_app
from app.player import PlayerEngine, PlayerFSMState
from app.ui.catalog import (
    extract_catalog_query,
    format_duration_compact,
    render_az_bar,
    render_pagination_bar,
    render_toast,
    slice_queue_window,
)

_SPECIAL_TITLES: tuple[str, ...] = (
    "Ángel Nocturno",
    "Épico Final",
    "Ídolo Local",
    "Ópera Pop",
    "Último Tren",
    "Ñandú Groove",
    "1984 Synthwave",
    "#1 Hit Verano",
)


def _seed_media_row(
    db: Database,
    tmp_path: Path,
    *,
    title: str,
    rel_name: str,
    stage: str,
    media_type: str,
    duration_sec: float,
    ad_priority: int = 2,
    active: bool = True,
) -> MediaFile:
    return db.upsert_media(
        title=title,
        filepath=str((tmp_path / rel_name).resolve()),
        stage=stage,
        media_type=media_type,
        file_size=1024,
        file_mtime=1.0,
        duration_sec=duration_sec,
        width=1280,
        height=720,
        video_codec="h264",
        pix_fmt="yuv420p",
        audio_codec="aac",
        faststart=stage == "cast",
        format_status="ready" if stage == "cast" else "needs_conversion",
        ad_priority=ad_priority,
        active=active,
    )


def _seed_scale_dataset(
    db: Database,
    tmp_path: Path,
) -> tuple[list[MediaFile], list[MediaFile], list[MediaFile]]:
    videos: list[MediaFile] = []
    for idx, title in enumerate(_SPECIAL_TITLES):
        videos.append(
            _seed_media_row(
                db,
                tmp_path,
                title=title,
                rel_name=f"v_special_{idx:03d}.mp4",
                stage="cast",
                media_type="video",
                duration_sec=100.0 + idx * 10.0,
            )
        )
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    for idx in range(len(_SPECIAL_TITLES), 300):
        ltr = alphabet[idx % len(alphabet)]
        videos.append(
            _seed_media_row(
                db,
                tmp_path,
                title=f"{ltr} Tema {idx:03d}",
                rel_name=f"v_{idx:03d}.mp4",
                stage="cast",
                media_type="video",
                duration_sec=90.0 + (idx % 120) * 2.0,
            )
        )

    ads: list[MediaFile] = []
    for idx in range(20):
        ads.append(
            _seed_media_row(
                db,
                tmp_path,
                title=f"Anuncio {idx + 1:02d}",
                rel_name=f"ad_{idx:02d}.mp4",
                stage="cast",
                media_type="ad",
                duration_sec=20.0,
                ad_priority=(idx % 3) + 1,
                active=(idx % 4 != 0),
            )
        )

    raws: list[MediaFile] = []
    for idx in range(5):
        raws.append(
            _seed_media_row(
                db,
                tmp_path,
                title=f"Raw Clip {idx + 1}",
                rel_name=f"raw_{idx}.mkv",
                stage="raw",
                media_type="ad" if idx == 4 else "video",
                duration_sec=60.0,
            )
        )
    return videos, ads, raws


def test_database_list_media_page_pagination_az_search_and_sorts(tmp_path: Path) -> None:
    db = Database(tmp_path / "scale.db")
    db.init_schema()
    videos, _, _ = _seed_scale_dataset(db, tmp_path)

    page_desk = db.list_media_page(stage="cast", media_type="video", page=1, page_size=25)
    assert page_desk.total == 300
    assert page_desk.total_pages == 12
    assert len(page_desk.items) == 25
    assert "Ñ" in page_desk.available_letters
    assert "#" in page_desk.available_letters

    page_mob = db.list_media_page(stage="cast", media_type="video", page=999, page_size=20)
    assert page_mob.total_pages == 15
    assert page_mob.page == 15
    assert len(page_mob.items) == 20

    # Acentos agrupados en su letra base y available_letters sin filtrar por letra
    for letter, expected in (
        ("A", "Ángel Nocturno"),
        ("E", "Épico Final"),
        ("I", "Ídolo Local"),
        ("O", "Ópera Pop"),
        ("U", "Último Tren"),
        ("Ñ", "Ñandú Groove"),
        ("#", "1984 Synthwave"),
    ):
        found = db.list_media_page(
            stage="cast",
            media_type="video",
            letter=letter,
            page_size=50,
        )
        assert expected in {it.title for it in found.items}
        assert len(found.available_letters) > 2

    # Búsqueda + exclude_ids
    excluded = {videos[0].id}
    searched = db.list_media_page(
        stage="cast",
        media_type="video",
        search="Nocturno",
        exclude_ids=excluded,
    )
    assert searched.total == 0

    # 5 ordenaciones whitelisted
    asc_titles = [
        it.title
        for it in db.list_media_page(stage="cast", media_type="video", sort="title_asc").items
    ]
    desc_titles = [
        it.title
        for it in db.list_media_page(stage="cast", media_type="video", sort="title_desc").items
    ]
    assert asc_titles[0] != desc_titles[0]

    longest = db.list_media_page(stage="cast", media_type="video", sort="duration_desc").items
    shortest = db.list_media_page(stage="cast", media_type="video", sort="duration_asc").items
    assert (longest[0].duration_sec or 0) >= (shortest[0].duration_sec or 0)

    newest = db.list_media_page(stage="cast", media_type="video", sort="newest").items
    assert newest[0].id > newest[-1].id


def test_database_bulk_playlist_queue_and_ads_ops(tmp_path: Path) -> None:
    db = Database(tmp_path / "scale.db")
    db.init_schema()
    videos, ads, raws = _seed_scale_dataset(db, tmp_path)

    filtered_ids = db.list_media_ids(stage="cast", media_type="video", letter="A")
    assert len(filtered_ids) > 1

    pl = db.create_playlist("Escala")
    inserted = db.add_playlist_items_bulk(pl.id, filtered_ids)
    assert inserted == len(filtered_ids)
    assert db.add_playlist_items_bulk(pl.id, filtered_ids, skip_duplicates=True) == 0
    assert db.get_playlist_media_ids(pl.id) == set(filtered_ids)

    items = db.get_playlist_items(pl.id)
    assert db.move_playlist_item_to_top(pl.id, items[-1].id) is True
    assert db.get_playlist_items(pl.id)[0].id == items[-1].id
    assert db.move_playlist_item_to_top(pl.id, items[-1].id) is False
    assert db.clear_playlist_items(pl.id) == len(filtered_ids)
    assert db.get_playlist_items(pl.id) == []

    # Reordenación en cola
    q_items = db.replace_queue_from_media_ids([videos[i].id for i in range(5)])
    assert db.move_queue_item_after(q_items[4].id, q_items[1].id) is True
    assert [it.id for it in db.list_queue()] == [
        q_items[0].id,
        q_items[1].id,
        q_items[4].id,
        q_items[2].id,
        q_items[3].id,
    ]
    assert db.move_queue_item_after(q_items[3].id, None) is True
    assert db.list_queue()[0].id == q_items[3].id

    # Activación/desactivación masiva solo sobre anuncios en cast/
    raw_ad = raws[-1]
    assert raw_ad.media_type == "ad" and raw_ad.stage == "raw"
    assert db.set_all_cast_ads_active(False) == len(ads)
    assert db.list_active_cast_ads() == []
    raw_ad_after = db.get_media_by_id(raw_ad.id)
    assert raw_ad_after is not None and raw_ad_after.active is True
    assert db.set_all_cast_ads_active(True) == len(ads)
    assert len(db.list_active_cast_ads()) == len(ads)


async def test_heartbeat_tick_sends_only_lightweight_signals(tmp_path: Path) -> None:
    db = Database(tmp_path / "scale.db")
    db.init_schema()
    cast = MockChromecastController()
    await cast.connect()
    bus = EventBus()
    state_calls = 0
    signal_calls = 0

    def _on_state() -> None:
        nonlocal state_calls
        state_calls += 1

    def _on_signals() -> None:
        nonlocal signal_calls
        signal_calls += 1

    engine = PlayerEngine(
        db,
        cast,
        bus,
        on_state_change=_on_state,
        on_heartbeat_signals=_on_signals,
    )
    v = _seed_media_row(
        db,
        tmp_path,
        title="Tema Test",
        rel_name="tema.mp4",
        stage="cast",
        media_type="video",
        duration_sec=180.0,
    )
    await engine.play_media_now(v.id)
    assert engine.fsm_state == PlayerFSMState.PLAYING
    state_calls = 0
    signal_calls = 0

    sub = bus.subscribe("desktop", "panel")
    try:
        await engine._heartbeat_tick()
        assert signal_calls == 1
        assert state_calls == 0
    finally:
        bus.unsubscribe(sub)

    app = create_app(db_path=tmp_path / "app.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app):
        app_bus = app.state.event_bus
        d_sub = app_bus.subscribe("desktop", "panel")
        m_sub = app_bus.subscribe("mobile", "player")
        try:
            broadcast_player_signals(app)
            d_event = await asyncio.wait_for(d_sub.queue.get(), timeout=1.0)
            m_event = await asyncio.wait_for(m_sub.queue.get(), timeout=1.0)
            assert "datastar-patch-signals" in d_event
            assert "datastar-patch-elements" not in d_event
            assert "datastar-patch-signals" in m_event
            assert "datastar-patch-elements" not in m_event
        finally:
            app_bus.unsubscribe(d_sub)
            app_bus.unsubscribe(m_sub)


def test_move_queue_item_next_and_slice_queue_window(tmp_path: Path) -> None:
    db = Database(tmp_path / "scale.db")
    db.init_schema()
    videos, _, _ = _seed_scale_dataset(db, tmp_path)
    queue = db.replace_queue_from_media_ids([v.id for v in videos[:150]])
    current_item = queue[10]
    db.update_player_state(current_queue_item_id=current_item.id)

    window = slice_queue_window(queue, current_item.id, limit=25)
    assert len(window.played) == 10
    assert len(window.visible) == 26
    assert window.visible[0].id == current_item.id
    assert window.remaining_count == 114
    assert window.remaining_duration_sec > 0
    assert window.total_duration_sec > window.remaining_duration_sec

    expanded = slice_queue_window(queue, current_item.id, limit=0)
    assert len(expanded.visible) == 140
    assert expanded.remaining_count == 0
    assert format_duration_compact(3720) == "1h 02m"
    assert format_duration_compact(125) == "2m 05s"

    cast = MockChromecastController()
    bus = EventBus()
    notified = 0

    def _on_state() -> None:
        nonlocal notified
        notified += 1

    engine = PlayerEngine(db, cast, bus, on_state_change=_on_state)
    assert engine.move_queue_item_next(current_item.id) is False
    assert engine.move_queue_item_next(queue[80].id) is True
    assert notified == 1
    reordered = db.list_queue()
    assert reordered[11].id == queue[80].id


def test_catalog_helpers_toast_shells_and_thumb_cache_control(tmp_path: Path) -> None:
    az_html = str(
        render_az_bar(
            active_letter="A",
            available_letters=("A", "M", "Ñ"),
            letter_signal="letter",
            page_signal="page",
            endpoint="/panel/catalog",
        )
    )
    assert "az-btn is-active" in az_html
    assert "az-btn is-empty" in az_html
    assert "disabled" in az_html

    pag_html = str(
        render_pagination_bar(
            page=2,
            total_pages=12,
            total=300,
            page_size=25,
            page_signal="page",
            endpoint="/panel/catalog",
        )
    )
    assert "Mostrando 26–50 de 300" in pag_html
    assert "Pág. 2 / 12" in pag_html

    t1 = str(render_toast("Añadido", kind="success"))
    t2 = str(render_toast("Error", kind="error", mobile=True))
    assert 'id="barcast-toast"' in t1
    assert 'id="mobile-toast"' in t2
    assert "toast-item-" in t1 and "mobile-toast-item-" in t2

    fake_req = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/library/list",
            "query_string": b"search=rock&page=3&letter=a",
            "headers": [],
        }
    )
    query = extract_catalog_query(
        fake_req,
        None,
        valid_filters=frozenset({"all", "raw"}),
        hide_added_key="hide",
    )
    assert query.search == "rock"
    assert query.page == 3
    assert query.letter == "A"
    assert query.sort == "title_asc"

    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        assert 'id="barcast-toast"' in client.get("/").text
        assert 'id="mobile-toast"' in client.get("/m").text

        thumbs_dir = tmp_path / ".thumbs"
        thumbs_dir.mkdir(parents=True, exist_ok=True)
        thumb_file = thumbs_dir / "demo.jpg"
        thumb_file.write_bytes(b"\xff\xd8\xff\xd9")
        app.state.db.set_setting("thumbnails_folder", str(thumbs_dir))
        media = app.state.db.upsert_media(
            title="Thumb Demo",
            filepath=str(tmp_path / "demo.mp4"),
            stage="cast",
            media_type="video",
            file_size=10,
            file_mtime=1.0,
            duration_sec=10.0,
            width=640,
            height=360,
            video_codec="h264",
            pix_fmt="yuv420p",
            audio_codec="aac",
            faststart=True,
            format_status="ready",
            thumbnail_path="demo.jpg",
        )
        resp = client.get(f"/thumbs/{media.id}")
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "public, max-age=3600"
