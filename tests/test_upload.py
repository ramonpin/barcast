"""Tests de subidas HTTP streaming (`multipart/form-data`), saneamiento y límite de tamaño."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi import UploadFile
from fastapi.testclient import TestClient

from app.converter import sanitize_filename, save_upload_streaming
from app.main import create_app


def _configure_dirs(app, tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "media"
    dirs = {
        "videos_raw": root / "videos" / "raw",
        "videos_cast": root / "videos" / "cast",
        "videos_backup": root / "videos" / "backup",
        "ads_raw": root / "anuncios" / "raw",
        "ads_cast": root / "anuncios" / "cast",
        "ads_backup": root / "anuncios" / "backup",
        "thumbs": root / ".thumbs",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    app.state.db.set_settings(
        {
            "videos_raw_folder": str(dirs["videos_raw"]),
            "videos_cast_folder": str(dirs["videos_cast"]),
            "videos_backup_folder": str(dirs["videos_backup"]),
            "ads_raw_folder": str(dirs["ads_raw"]),
            "ads_cast_folder": str(dirs["ads_cast"]),
            "ads_backup_folder": str(dirs["ads_backup"]),
            "thumbnails_folder": str(dirs["thumbs"]),
        }
    )
    return dirs


def test_sanitize_filename_guards() -> None:
    assert sanitize_filename("../../evil/mi video.mp4") == "mi video.mp4"
    with pytest.raises(ValueError):
        sanitize_filename("script.exe")
    with pytest.raises(ValueError):
        sanitize_filename(".hidden.mp4")


async def test_save_upload_streaming_size_limit_cleans_tmp(tmp_path: Path) -> None:
    big = UploadFile(file=io.BytesIO(b"x" * 2048), filename="grande.mp4")
    with pytest.raises(ValueError, match="tamaño máximo"):
        await save_upload_streaming(big, target_dir=tmp_path, max_bytes=1024)
    assert list(tmp_path.glob("*.upload.tmp")) == []
    assert not (tmp_path / "grande.mp4").exists()


def test_upload_endpoints_desktop_and_mobile_require_target_type(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "barcast.db", scan_on_startup=False, use_mock_cast=True)
    with TestClient(app) as client:
        dirs = _configure_dirs(app, tmp_path)

        # Falta target_type o inválido -> 422
        assert (
            client.post(
                "/library/upload",
                files={"file": ("a.mp4", b"dummy", "video/mp4")},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/m/converter/upload",
                data={"target_type": "invalid"},
                files={"file": ("a.mp4", b"dummy", "video/mp4")},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/library/upload",
                data={"target_type": "video"},
                files={"file": ("malware.sh", b"echo hi", "text/plain")},
            ).status_code
            == 422
        )

        # Subida válida vídeo en escritorio
        up_video = client.post(
            "/library/upload",
            data={"target_type": "video"},
            files={"file": ("../../cancion.mp4", b"fake-mp4-bytes", "video/mp4")},
            follow_redirects=False,
        )
        assert up_video.status_code == 303
        assert (dirs["videos_raw"] / "cancion.mp4").is_file()
        assert list(dirs["videos_raw"].glob("*.upload.tmp")) == []

        # Subida válida anuncio en móvil
        up_ad = client.post(
            "/m/converter/upload",
            data={"target_type": "ad"},
            files={"file": ("promo.mp4", b"fake-ad-bytes", "video/mp4")},
            follow_redirects=False,
        )
        assert up_ad.status_code == 303
        assert (dirs["ads_raw"] / "promo.mp4").is_file()
