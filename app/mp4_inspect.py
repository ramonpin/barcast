"""Inspector binario de átomos MP4 (`faststart`) y generación de miniaturas JPG."""

from __future__ import annotations

import asyncio
import os
import struct
from pathlib import Path
from typing import BinaryIO

_HEADER_STRUCT = struct.Struct(">I4s")
_EXT_SIZE_STRUCT = struct.Struct(">Q")


def _read_box_header(fh: BinaryIO, offset: int, file_size: int) -> tuple[bytes, int] | None:
    """Lee la cabecera de un box MP4 y devuelve `(atom_type, box_size)` o `None`."""
    fh.seek(offset)
    header = fh.read(8)
    if len(header) < 8:
        return None

    size, atom_type = _HEADER_STRUCT.unpack(header)
    if size == 1:
        ext_raw = fh.read(8)
        if len(ext_raw) < 8:
            return None
        (ext_size,) = _EXT_SIZE_STRUCT.unpack(ext_raw)
        if ext_size < 16:
            return None
        return atom_type, ext_size

    if size == 0:
        return atom_type, file_size - offset

    if size < 8:
        return None

    return atom_type, size


def has_faststart(path: Path) -> bool:
    """Comprueba en < 1 ms si el átomo MP4 `moov` precede a `mdat`.

    Recorre únicamente las cabeceras de nivel superior del archivo MP4,
    soportando tamaños estándar de 32 bits, extendidos de 64 bits (`size == 1`)
    y átomos hasta final de fichero (`size == 0`).
    """
    try:
        file_size = path.stat().st_size
        if file_size < 8:
            return False

        with path.open("rb") as fh:
            offset = 0
            while offset + 8 <= file_size:
                parsed = _read_box_header(fh, offset, file_size)
                if parsed is None:
                    return False

                atom_type, box_size = parsed
                if atom_type == b"moov":
                    return True
                if atom_type == b"mdat":
                    return False

                offset += box_size
    except OSError:
        return False

    return False


async def _run_ffmpeg_thumb(source: Path, tmp_dest: Path, seek_sec: float) -> bool:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-ss",
        f"{seek_sec:.2f}",
        "-i",
        str(source),
        "-frames:v",
        "1",
        "-vf",
        "scale=320:-1",
        "-q:v",
        "4",
        str(tmp_dest),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        rc = await proc.wait()
    except OSError:
        return False
    return rc == 0 and tmp_dest.is_file() and tmp_dest.stat().st_size > 0


async def generate_thumbnail(
    source: Path,
    dest: Path,
    duration_sec: float | None = None,
) -> bool:
    """Genera de forma atómica una miniatura JPG con `ffmpeg`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_suffix(".tmp.jpg")
    seek_sec = min(5.0, duration_sec * 0.2) if (duration_sec and duration_sec > 2.0) else 0.0

    try:
        ok = await _run_ffmpeg_thumb(source, tmp_dest, seek_sec)
        if not ok and seek_sec > 0.0:
            ok = await _run_ffmpeg_thumb(source, tmp_dest, 0.0)
        if ok:
            os.replace(tmp_dest, dest)
            return True
        return False
    finally:
        if tmp_dest.exists():
            try:
                tmp_dest.unlink()
            except OSError:
                pass
