"""Tests del inspector binario MP4 (`has_faststart`) y generación de miniaturas."""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path

from app.mp4_inspect import generate_thumbnail, has_faststart


def _box(atom_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), atom_type) + payload


def _box64(atom_type: bytes, payload: bytes) -> bytes:
    total = 16 + len(payload)
    return struct.pack(">I4sQ", 1, atom_type, total) + payload


def test_has_faststart_moov_before_mdat(tmp_path: Path) -> None:
    p = tmp_path / "fast.mp4"
    p.write_bytes(_box(b"ftyp", b"isom" * 3) + _box(b"moov", b"\x00" * 16) + _box(b"mdat", b"abcd"))
    assert has_faststart(p) is True


def test_has_faststart_mdat_before_moov(tmp_path: Path) -> None:
    p = tmp_path / "slow.mp4"
    p.write_bytes(_box(b"ftyp", b"isom" * 3) + _box(b"mdat", b"abcd") + _box(b"moov", b"\x00" * 16))
    assert has_faststart(p) is False


def test_has_faststart_supports_64bit_extended_box(tmp_path: Path) -> None:
    p = tmp_path / "ext64.mp4"
    data = (
        _box(b"ftyp", b"isom" * 2)
        + _box64(b"free", b"\x00" * 24)
        + _box(b"moov", b"\x00" * 12)
        + _box(b"mdat", b"\x01" * 12)
    )
    p.write_bytes(data)
    assert has_faststart(p) is True


def test_has_faststart_invalid_and_truncated_files(tmp_path: Path) -> None:
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not an mp4 file")
    assert has_faststart(bad) is False

    tiny = tmp_path / "tiny.mp4"
    tiny.write_bytes(b"\x00\x00")
    assert has_faststart(tiny) is False

    missing = tmp_path / "missing.mp4"
    assert has_faststart(missing) is False


async def test_generate_thumbnail_from_synthetic_video(tmp_path: Path) -> None:
    video = tmp_path / "clip.mp4"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=duration=1:size=320x240:rate=10",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(video),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert await proc.wait() == 0

    thumb = tmp_path / ".thumbs" / "clip.jpg"
    ok = await generate_thumbnail(video, thumb, duration_sec=1.0)
    assert ok is True
    assert thumb.is_file()
    header = thumb.read_bytes()[:3]
    assert header == b"\xff\xd8\xff"
