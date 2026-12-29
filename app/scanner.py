"""Escáner multimedia independiente (`videos/` y `anuncios/`) con caché en SQLite."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path

from app.database import Database, MediaFile
from app.mp4_inspect import generate_thumbnail, has_faststart

VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mp4",
        ".m4v",
        ".mkv",
        ".avi",
        ".mov",
        ".webm",
        ".ts",
        ".flv",
        ".wmv",
        ".mpg",
        ".mpeg",
    }
)

IMAGE_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})

IGNORED_SUFFIXES: tuple[str, ...] = (".tmp.mp4", ".upload.tmp", ".part", ".tmp.jpg")


def is_image_file(path: Path) -> bool:
    """Indica si la ruta corresponde a una imagen estática soportada."""
    return path.suffix.lower() in IMAGE_EXTENSIONS


@dataclass(slots=True, frozen=True)
class ProbeResult:
    """Metadatos mínimos extraídos mediante `ffprobe`."""

    duration_sec: float | None
    width: int | None
    height: int | None
    video_codec: str | None
    pix_fmt: str | None
    audio_codec: str | None


@dataclass(slots=True, frozen=True)
class ScanSummary:
    """Resumen de una ejecución de escaneo completo."""

    scanned: int
    cached_hits: int
    probed: int
    removed: int
    errors: int


def is_scannable_file(path: Path, *, allow_images: bool = False) -> bool:
    """Filtra archivos multimedia reales ignorando ocultos y temporales."""
    if not path.is_file():
        return False
    name = path.name
    if name.startswith("."):
        return False
    lower_name = name.lower()
    if lower_name.endswith(IGNORED_SUFFIXES):
        return False
    ext = path.suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        return True
    return allow_images and ext in IMAGE_EXTENSIONS


def ensure_media_directories(settings: dict[str, str]) -> None:
    """Crea de forma idempotente todas las carpetas configuradas de medios."""
    keys = (
        "videos_raw_folder",
        "videos_cast_folder",
        "videos_backup_folder",
        "ads_raw_folder",
        "ads_cast_folder",
        "ads_backup_folder",
        "thumbnails_folder",
    )
    for key in keys:
        folder = settings.get(key)
        if folder:
            Path(folder).mkdir(parents=True, exist_ok=True)


def _opt_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(str(value))
    except ValueError:
        return None


def _opt_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return text or None


def _extract_duration(payload: dict[str, object]) -> float | None:
    fmt = payload.get("format")
    if not isinstance(fmt, dict) or fmt.get("duration") is None:
        return None
    try:
        return float(fmt["duration"])
    except (TypeError, ValueError):
        return None


def _find_primary_streams(
    streams: list[object],
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    video_stream: dict[str, object] | None = None
    audio_stream: dict[str, object] | None = None
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        codec_type = stream.get("codec_type")
        if codec_type == "video" and video_stream is None:
            video_stream = stream
        elif codec_type == "audio" and audio_stream is None:
            audio_stream = stream
    return video_stream, audio_stream


def _parse_probe_payload(stdout: bytes) -> ProbeResult | None:
    try:
        payload = json.loads(stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None

    streams = payload.get("streams")
    if not isinstance(streams, list):
        return None

    video_stream, audio_stream = _find_primary_streams(streams)
    if video_stream is None:
        return None

    return ProbeResult(
        duration_sec=_extract_duration(payload),
        width=_opt_int(video_stream.get("width")),
        height=_opt_int(video_stream.get("height")),
        video_codec=_opt_str(video_stream.get("codec_name")),
        pix_fmt=_opt_str(video_stream.get("pix_fmt")),
        audio_codec=_opt_str(audio_stream.get("codec_name")) if audio_stream else None,
    )


async def probe_media(path: Path) -> ProbeResult | None:
    """Inspecciona un archivo con `ffprobe` (flags compatibles con 4.4+ y 6.x)."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,pix_fmt",
        "-of",
        "json",
        str(path),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _stderr = await proc.communicate()
    except OSError:
        return None

    if proc.returncode != 0 or not stdout:
        return None

    return _parse_probe_payload(stdout)


def classify_format_status(
    path: Path,
    stage: str,
    probe: ProbeResult | None,
    faststart: bool,
    max_height: int,
) -> str:
    """Clasifica el estado de compatibilidad del archivo para Chromecast."""
    if probe is None:
        return "error"
    if stage == "cast":
        return "ready"
    if is_image_file(path):
        has_dims = (
            probe.width is not None
            and probe.width > 0
            and probe.height is not None
            and probe.height > 0
        )
        return "needs_conversion" if has_dims else "error"

    video_ok = (
        probe.video_codec == "h264"
        and probe.pix_fmt == "yuv420p"
        and (probe.height is None or probe.height <= max_height)
    )
    audio_ok = probe.audio_codec is None or probe.audio_codec == "aac"
    if video_ok and audio_ok:
        if path.suffix.lower() == ".mp4" and faststart:
            return "ready_to_move"
        return "needs_remux"
    return "needs_conversion"


def _parse_max_height(raw: str) -> int:
    try:
        value = int(raw)
        return value if value > 0 else 1080
    except ValueError:
        return 1080


def _parse_image_duration(raw: str | None) -> float:
    if raw is None:
        return 10.0
    try:
        value = float(raw.strip())
    except ValueError:
        return 10.0
    return max(1.0, min(300.0, value))


def _friendly_title(path: Path) -> str:
    return path.stem.replace("_", " ").strip() or path.name


@dataclass(slots=True, frozen=True)
class _FileOutcome:
    cached_hit: bool = False
    probed: bool = False
    error: bool = False


def _is_cache_hit(
    existing: MediaFile | None,
    stage: str,
    media_type: str,
    size: int,
    mtime: float,
) -> bool:
    return (
        existing is not None
        and existing.stage == stage
        and existing.media_type == media_type
        and existing.file_size == size
        and existing.file_mtime == mtime
    )


async def _ensure_thumbnail(
    source: Path,
    media_id: int,
    duration_sec: float | None,
    thumbs_dir: Path,
    db: Database,
    existing_thumb: str | None = None,
) -> None:
    thumb_name = existing_thumb or f"{media_id}.jpg"
    thumb_file = thumbs_dir / thumb_name
    if thumb_file.is_file():
        return
    if await generate_thumbnail(source, thumb_file, duration_sec):
        db.update_media_thumbnail(media_id, thumb_name)


def _resolved_probe_duration(
    probe: ProbeResult | None,
    *,
    is_img: bool,
    default_image_duration: float,
) -> float | None:
    if probe is None:
        return None
    return default_image_duration if is_img else probe.duration_sec


async def _handle_cache_hit(
    resolved: Path,
    existing: MediaFile,
    *,
    is_img: bool,
    thumbs_dir: Path,
    generate_thumbs: bool,
    db: Database,
) -> _FileOutcome:
    if existing.format_status == "error":
        return _FileOutcome(cached_hit=True, error=True)
    if generate_thumbs:
        thumb_seek = 0.0 if is_img else existing.duration_sec
        await _ensure_thumbnail(
            resolved,
            existing.id,
            thumb_seek,
            thumbs_dir,
            db,
            existing.thumbnail_path,
        )
    return _FileOutcome(cached_hit=True)


async def _scan_single_file(
    resolved: Path,
    *,
    stage: str,
    media_type: str,
    thumbs_dir: Path,
    max_height: int,
    generate_thumbs: bool,
    db: Database,
    default_image_duration: float = 10.0,
) -> _FileOutcome:
    try:
        stat = resolved.stat()
    except OSError:
        return _FileOutcome(error=True)

    canonical = str(resolved)
    is_img = is_image_file(resolved)
    existing = db.get_media_by_filepath(canonical)
    if _is_cache_hit(existing, stage, media_type, stat.st_size, stat.st_mtime):
        assert existing is not None
        return await _handle_cache_hit(
            resolved,
            existing,
            is_img=is_img,
            thumbs_dir=thumbs_dir,
            generate_thumbs=generate_thumbs,
            db=db,
        )

    probe = await probe_media(resolved)
    faststart = has_faststart(resolved) if resolved.suffix.lower() in {".mp4", ".m4v"} else False
    status = classify_format_status(resolved, stage, probe, faststart, max_height)
    duration_sec = _resolved_probe_duration(
        probe,
        is_img=is_img,
        default_image_duration=default_image_duration,
    )

    media = db.upsert_media(
        title=_friendly_title(resolved),
        filepath=canonical,
        stage=stage,
        media_type=media_type,
        file_size=stat.st_size,
        file_mtime=stat.st_mtime,
        duration_sec=duration_sec,
        width=probe.width if probe else None,
        height=probe.height if probe else None,
        video_codec=probe.video_codec if probe else None,
        pix_fmt=probe.pix_fmt if probe else None,
        audio_codec=probe.audio_codec if probe else None,
        faststart=faststart,
        format_status=status,
    )

    if generate_thumbs and probe is not None:
        await _ensure_thumbnail(resolved, media.id, 0.0 if is_img else duration_sec, thumbs_dir, db)

    return _FileOutcome(probed=True, error=status == "error")


async def _scan_root(
    root: Path,
    *,
    stage: str,
    media_type: str,
    thumbs_dir: Path,
    max_height: int,
    generate_thumbs: bool,
    db: Database,
    default_image_duration: float = 10.0,
) -> ScanSummary:
    seen_paths: set[str] = set()
    scanned = 0
    cached_hits = 0
    probed = 0
    errors = 0
    allow_images = stage == "raw" and media_type == "ad"

    if root.is_dir():
        entries = sorted(
            p for p in root.iterdir() if is_scannable_file(p, allow_images=allow_images)
        )
        for entry in entries:
            resolved = entry.resolve()
            seen_paths.add(str(resolved))
            scanned += 1
            outcome = await _scan_single_file(
                resolved,
                stage=stage,
                media_type=media_type,
                thumbs_dir=thumbs_dir,
                max_height=max_height,
                generate_thumbs=generate_thumbs,
                db=db,
                default_image_duration=default_image_duration,
            )
            cached_hits += int(outcome.cached_hit)
            probed += int(outcome.probed)
            errors += int(outcome.error)

    removed = db.delete_media_missing_paths(stage, media_type, seen_paths)
    return ScanSummary(
        scanned=scanned,
        cached_hits=cached_hits,
        probed=probed,
        removed=removed,
        errors=errors,
    )


async def scan_all(db: Database, *, generate_thumbs: bool = True) -> ScanSummary:
    """Escanea `videos/` y `anuncios/` (`raw/` y `cast/`) usando caché `(size, mtime)`."""
    settings = db.get_settings()
    ensure_media_directories(settings)

    thumbs_dir = Path(settings["thumbnails_folder"])
    max_height = _parse_max_height(settings.get("converter_max_height", "1080"))
    default_image_duration = _parse_image_duration(settings.get("ads_image_duration_sec", "10"))

    roots: list[tuple[Path, str, str]] = [
        (Path(settings["videos_cast_folder"]), "cast", "video"),
        (Path(settings["videos_raw_folder"]), "raw", "video"),
        (Path(settings["ads_cast_folder"]), "cast", "ad"),
        (Path(settings["ads_raw_folder"]), "raw", "ad"),
    ]

    scanned = cached_hits = probed = removed = errors = 0
    for root, stage, media_type in roots:
        summary = await _scan_root(
            root,
            stage=stage,
            media_type=media_type,
            thumbs_dir=thumbs_dir,
            max_height=max_height,
            generate_thumbs=generate_thumbs,
            db=db,
            default_image_duration=default_image_duration,
        )
        scanned += summary.scanned
        cached_hits += summary.cached_hits
        probed += summary.probed
        removed += summary.removed
        errors += summary.errors

    return ScanSummary(
        scanned=scanned,
        cached_hits=cached_hits,
        probed=probed,
        removed=removed,
        errors=errors,
    )
