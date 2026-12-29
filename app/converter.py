"""Conversor asíncrono FFmpeg (`raw/` → `cast/`) y subidas HTTP en streaming."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from app.database import ConversionJob, Database, MediaFile, utc_now_iso
from app.mp4_inspect import generate_thumbnail, has_faststart
from app.scanner import VIDEO_EXTENSIONS, ensure_media_directories, probe_media

MAX_UPLOAD_BYTES = 1024 * 1024 * 1024  # 1 GB
UPLOAD_CHUNK_SIZE = 256 * 1024
_SAFE_STEM_RE = re.compile(r"[^\w\-. ()]+")


def sanitize_filename(filename: str) -> str:
    """Sanea el nombre de un archivo subido validando extensión de vídeo."""
    base = Path(filename.replace("\\", "/")).name.strip()
    if not base or base in {".", ".."} or base.startswith("."):
        raise ValueError("Nombre de archivo inválido")
    ext = Path(base).suffix.lower()
    if ext not in VIDEO_EXTENSIONS:
        raise ValueError(f"Extensión no soportada: {ext or '(sin extensión)'}")
    stem = _SAFE_STEM_RE.sub("_", Path(base).stem).strip(" ._")
    if not stem:
        stem = "video"
    return f"{stem}{ext}"


def deduplicate_path(dest_dir: Path, filename: str) -> Path:
    """Genera una ruta libre en `dest_dir` añadiendo ` (2)`, ` (3)`, etc. en colisión."""
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    ext = candidate.suffix
    index = 2
    while True:
        alt = dest_dir / f"{stem} ({index}){ext}"
        if not alt.exists():
            return alt
        index += 1


async def save_upload_streaming(
    upload_file: UploadFile,
    *,
    target_dir: Path,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> Path:
    """Guarda un archivo subido en streaming por chunks y lo renombra atómicamente."""
    clean_name = sanitize_filename(upload_file.filename or "")
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = deduplicate_path(target_dir, clean_name)
    tmp_path = final_path.with_name(f"{final_path.name}.upload.tmp")

    total_bytes = 0
    try:
        with tmp_path.open("wb") as fh:
            while True:
                chunk = await upload_file.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise ValueError("El archivo supera el tamaño máximo permitido (1 GB)")
                fh.write(chunk)
        if total_bytes == 0:
            raise ValueError("El archivo subido está vacío")
        os.replace(tmp_path, final_path)
        return final_path
    except Exception:
        if tmp_path.exists():
            with suppress(OSError):
                tmp_path.unlink()
        raise


def _low_priority_prefix() -> list[str]:
    prefix: list[str] = []
    if shutil.which("nice") is not None:
        prefix.extend(["nice", "-n", "10"])
    if shutil.which("ionice") is not None:
        prefix.extend(["ionice", "-c", "3"])
    return prefix


def _parse_int(raw: str | None, default: int, *, low: int, high: int) -> int:
    if raw is None:
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    return max(low, min(high, val))


def build_remux_command(source: Path, tmp_target: Path) -> list[str]:
    """Comando FFmpeg para remux rápido sin recodificar (`+faststart`)."""
    return [
        *_low_priority_prefix(),
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(tmp_target),
    ]


def build_convert_command(
    source: Path,
    tmp_target: Path,
    settings: Mapping[str, str],
) -> list[str]:
    """Comando FFmpeg al perfil óptimo Chromecast (H.264 High 4.1 yuv420p + AAC)."""
    max_height = _parse_int(settings.get("converter_max_height"), 1080, low=120, high=2160)
    crf = _parse_int(settings.get("converter_crf"), 23, low=16, high=35)
    audio_bitrate = settings.get("converter_audio_bitrate", "192k").strip() or "192k"
    threads = _parse_int(settings.get("converter_threads"), 0, low=0, high=64)

    cmd = [
        *_low_priority_prefix(),
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-vf",
        f"scale=-2:min(ih\\,{max_height})",
        "-c:v",
        "libx264",
        "-profile:v",
        "high",
        "-level",
        "4.1",
        "-pix_fmt",
        "yuv420p",
        "-crf",
        str(crf),
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-ac",
        "2",
        "-movflags",
        "+faststart",
    ]
    if threads > 0:
        cmd.extend(["-threads", str(threads)])
    cmd.extend(["-progress", "pipe:1", "-nostats", str(tmp_target)])
    return cmd


@dataclass(slots=True, frozen=True)
class ProgressSnapshot:
    """Instantánea de progreso parseada desde `-progress pipe:1`."""

    progress: int = 0
    speed: str | None = None
    eta_sec: int | None = None


def _parse_speed_factor(raw_speed: str) -> float | None:
    clean = raw_speed.strip().rstrip("x").strip()
    try:
        factor = float(clean)
        return factor if factor > 0 else None
    except ValueError:
        return None


def update_progress_from_line(
    line: str,
    duration_sec: float | None,
    current: ProgressSnapshot,
) -> ProgressSnapshot:
    """Actualiza el snapshot con una línea `clave=valor` de FFmpeg `-progress`."""
    if "=" not in line:
        return current
    key, value = line.strip().split("=", 1)
    if key == "speed" and value and value != "N/A":
        return ProgressSnapshot(
            progress=current.progress,
            speed=value.strip(),
            eta_sec=current.eta_sec,
        )
    if key in {"out_time_us", "out_time_ms"} and duration_sec and duration_sec > 0:
        try:
            elapsed = int(value) / 1_000_000.0
        except ValueError:
            return current
        pct = max(0, min(99, int(round((elapsed / duration_sec) * 100.0))))
        eta: int | None = None
        if current.speed:
            factor = _parse_speed_factor(current.speed)
            if factor is not None:
                eta = max(0, int(round((duration_sec - elapsed) / factor)))
        return ProgressSnapshot(progress=pct, speed=current.speed, eta_sec=eta)
    if key == "progress" and value == "end":
        return ProgressSnapshot(progress=100, speed=current.speed, eta_sec=0)
    return current


def _action_for_status(format_status: str) -> str:
    if format_status == "ready_to_move":
        return "move"
    if format_status == "needs_remux":
        return "remux"
    return "convert"


def _folders_for_type(settings: Mapping[str, str], media_type: str) -> tuple[Path, Path]:
    if media_type == "ad":
        return Path(settings["ads_cast_folder"]), Path(settings["ads_backup_folder"])
    return Path(settings["videos_cast_folder"]), Path(settings["videos_backup_folder"])


def _cleanup_file(path: Path) -> None:
    if path.exists():
        with suppress(OSError):
            path.unlink()


def _apply_raw_post_action(source: Path, backup_dir: Path, action: str) -> None:
    if not source.exists():
        return
    if action == "delete":
        _cleanup_file(source)
        return
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = deduplicate_path(backup_dir, source.name)
    shutil.move(str(source), str(dest))


class ConverterService:
    """Cola secuencial (1 trabajo a la vez) para promocionar `raw/` → `cast/`."""

    def __init__(
        self,
        db: Database,
        *,
        on_progress: Callable[[ConversionJob], None] | None = None,
        on_jobs_change: Callable[[], None] | None = None,
    ) -> None:
        self.db = db
        self._on_progress = on_progress
        self._on_jobs_change = on_jobs_change
        self._wake_event = asyncio.Event()
        self._worker_task: asyncio.Task[None] | None = None
        self._active_job_id: int | None = None
        self._active_proc: asyncio.subprocess.Process | None = None
        self._cancelled_job_ids: set[int] = set()

    def _emit_jobs_change(self) -> None:
        if self._on_jobs_change is not None:
            self._on_jobs_change()

    def _emit_progress(self, job: ConversionJob) -> None:
        if self._on_progress is not None:
            self._on_progress(job)

    def enqueue_media(self, media_id: int) -> ConversionJob:
        media = self.db.get_media_by_id(media_id)
        if media is None:
            raise LookupError("Medio no encontrado")
        if media.stage != "raw":
            raise ValueError("Solo se pueden procesar archivos en raw/")
        if self.db.has_pending_job_for_media(media.id):
            raise ValueError("Este archivo ya tiene un trabajo en cola o ejecutándose")

        settings = self.db.get_settings()
        ensure_media_directories(settings)
        cast_dir, _backup_dir = _folders_for_type(settings, media.media_type)
        source = Path(media.filepath)
        target_name = f"{source.stem}.mp4"
        target_path = deduplicate_path(cast_dir, target_name)
        action = _action_for_status(media.format_status)

        job = self.db.create_conversion_job(
            media.id,
            str(source.resolve()),
            str(target_path.resolve()),
            action,
        )
        self._wake_event.set()
        self._emit_jobs_change()
        return job

    def enqueue_all_raw(self) -> list[ConversionJob]:
        created: list[ConversionJob] = []
        for item in self.db.list_media(stage="raw"):
            if item.format_status == "error":
                continue
            if self.db.has_pending_job_for_media(item.id):
                continue
            with suppress(ValueError, LookupError):
                created.append(self.enqueue_media(item.id))
        return created

    async def cancel_job(self, job_id: int) -> bool:
        job = self.db.get_conversion_job(job_id)
        if job is None:
            return False
        if job.status == "queued":
            self.db.update_conversion_job(
                job.id,
                status="cancelled",
                error_msg="Cancelado por el usuario",
                finished_at=utc_now_iso(),
            )
            self._emit_jobs_change()
            return True

        if job.status == "running" and self._active_job_id == job.id:
            self._cancelled_job_ids.add(job.id)
            proc = self._active_proc
            if proc is not None and proc.returncode is None:
                with suppress(ProcessLookupError):
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        proc.kill()
                    await proc.wait()
            return True
        return False

    async def _run_move(self, source: Path, tmp_target: Path) -> int:
        await asyncio.to_thread(shutil.copy2, source, tmp_target)
        return 0

    async def _run_ffmpeg_job(
        self,
        job: ConversionJob,
        cmd: list[str],
        duration_sec: float | None,
    ) -> int:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._active_proc = proc
        snapshot = ProgressSnapshot()
        last_emit = 0.0

        assert proc.stdout is not None
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            snapshot = update_progress_from_line(
                raw_line.decode("utf-8", errors="replace"),
                duration_sec,
                snapshot,
            )
            now = time.monotonic()
            if now - last_emit >= 0.4:
                last_emit = now
                updated = self.db.update_conversion_job(
                    job.id,
                    progress=snapshot.progress,
                    speed=snapshot.speed,
                    eta_sec=snapshot.eta_sec,
                )
                if updated is not None:
                    self._emit_progress(updated)

        return await proc.wait()

    async def _finalize_success(
        self,
        job: ConversionJob,
        media: MediaFile,
        source: Path,
        target: Path,
        tmp_target: Path,
        settings: Mapping[str, str],
    ) -> ConversionJob:
        os.replace(tmp_target, target)
        resolved_target = target.resolve()
        stat = resolved_target.stat()
        probe = await probe_media(resolved_target)
        faststart = has_faststart(resolved_target)

        thumbs_dir = Path(settings["thumbnails_folder"])
        thumb_name = f"{media.id}.jpg"
        thumb_ok = await generate_thumbnail(
            resolved_target,
            thumbs_dir / thumb_name,
            probe.duration_sec if probe else media.duration_sec,
        )

        self.db.promote_media_to_cast(
            media.id,
            new_filepath=str(resolved_target),
            file_size=stat.st_size,
            file_mtime=stat.st_mtime,
            duration_sec=probe.duration_sec if probe else media.duration_sec,
            width=probe.width if probe else media.width,
            height=probe.height if probe else media.height,
            video_codec=probe.video_codec if probe else media.video_codec,
            pix_fmt=probe.pix_fmt if probe else media.pix_fmt,
            audio_codec=probe.audio_codec if probe else media.audio_codec,
            faststart=faststart,
            thumbnail_path=thumb_name if thumb_ok else None,
        )

        _cast_dir, backup_dir = _folders_for_type(settings, media.media_type)
        post_action = settings.get("raw_post_action", "move_to_backup")
        _apply_raw_post_action(source, backup_dir, post_action)

        done = self.db.update_conversion_job(
            job.id,
            status="done",
            progress=100,
            eta_sec=0,
            finished_at=utc_now_iso(),
        )
        assert done is not None
        return done

    async def _finalize_failure(
        self,
        job: ConversionJob,
        media: MediaFile,
        previous_status: str,
        tmp_target: Path,
        *,
        cancelled: bool,
        error_msg: str,
    ) -> ConversionJob:
        _cleanup_file(tmp_target)
        self.db.update_media_format_status(media.id, previous_status)
        status = "cancelled" if cancelled else "failed"
        updated = self.db.update_conversion_job(
            job.id,
            status=status,
            error_msg=error_msg,
            finished_at=utc_now_iso(),
        )
        assert updated is not None
        return updated

    async def _execute_job(
        self,
        running: ConversionJob,
        media: MediaFile,
        source: Path,
        target: Path,
        tmp_target: Path,
        previous_status: str,
        settings: Mapping[str, str],
    ) -> ConversionJob:
        if not source.is_file():
            return await self._finalize_failure(
                running,
                media,
                previous_status,
                tmp_target,
                cancelled=False,
                error_msg="Archivo origen no encontrado en raw/",
            )

        if running.action == "move":
            rc = await self._run_move(source, tmp_target)
            if rc == 0:
                return await self._finalize_success(
                    running, media, source, target, tmp_target, settings
                )
            return await self._finalize_failure(
                running,
                media,
                previous_status,
                tmp_target,
                cancelled=False,
                error_msg="Error al mover el archivo a cast/",
            )

        cmd = (
            build_remux_command(source, tmp_target)
            if running.action == "remux"
            else build_convert_command(source, tmp_target, settings)
        )
        rc = await self._run_ffmpeg_job(running, cmd, media.duration_sec)
        cancelled = running.id in self._cancelled_job_ids
        if rc == 0 and not cancelled:
            return await self._finalize_success(
                running, media, source, target, tmp_target, settings
            )
        msg = "Cancelado por el usuario" if cancelled else f"FFmpeg salió con código {rc}"
        return await self._finalize_failure(
            running,
            media,
            previous_status,
            tmp_target,
            cancelled=cancelled,
            error_msg=msg,
        )

    async def process_next_job(self) -> ConversionJob | None:
        """Ejecuta el siguiente trabajo en cola de forma atómica (1 a la vez)."""
        job = self.db.get_next_queued_job()
        if job is None:
            return None

        media = self.db.get_media_by_id(job.media_id) if job.media_id is not None else None
        if media is None:
            return self.db.update_conversion_job(
                job.id,
                status="failed",
                error_msg="El registro del archivo ya no existe",
                finished_at=utc_now_iso(),
            )

        settings = self.db.get_settings()
        ensure_media_directories(settings)
        source = Path(job.source_path)
        cast_dir, _backup_dir = _folders_for_type(settings, media.media_type)
        target = deduplicate_path(cast_dir, f"{source.stem}.mp4")
        tmp_target = target.with_name(f"{target.stem}.tmp.mp4")
        previous_status = media.format_status

        self._active_job_id = job.id
        self.db.update_media_format_status(media.id, "converting")
        running = self.db.update_conversion_job(
            job.id,
            status="running",
            target_path=str(target.resolve()),
            started_at=utc_now_iso(),
        )
        assert running is not None
        self._emit_jobs_change()

        try:
            result = await self._execute_job(
                running, media, source, target, tmp_target, previous_status, settings
            )
        except Exception as exc:
            cancelled = running.id in self._cancelled_job_ids
            result = await self._finalize_failure(
                running,
                media,
                previous_status,
                tmp_target,
                cancelled=cancelled,
                error_msg=str(exc),
            )
        finally:
            self._active_proc = None
            self._active_job_id = None
            self._cancelled_job_ids.discard(job.id)
            self._emit_jobs_change()

        return result

    async def _worker_loop(self) -> None:
        while True:
            processed = await self.process_next_job()
            if processed is not None:
                continue
            self._wake_event.clear()
            await self._wake_event.wait()

    def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._worker_loop())

    async def stop(self) -> None:
        if self._active_job_id is not None:
            await self.cancel_job(self._active_job_id)
        if self._worker_task is not None:
            self._worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker_task
            self._worker_task = None
