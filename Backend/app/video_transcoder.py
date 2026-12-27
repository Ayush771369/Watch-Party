import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

import imageio_ffmpeg


logger = logging.getLogger(__name__)


class VideoTranscodeError(Exception):
    """Raised when FFmpeg cannot decode or transcode an uploaded video."""


class TranscoderUnavailableError(Exception):
    """Raised when the bundled FFmpeg executable cannot be started."""


def _find_ffprobe_exe() -> str | None:
    configured_path = os.environ.get("FFPROBE_BINARY")
    if configured_path:
        executable = shutil.which(configured_path)
        if executable:
            return executable
        if Path(configured_path).is_file():
            return configured_path
        logger.warning("FFPROBE_BINARY is not executable; falling back to full transcoding.")
        return None

    executable = shutil.which("ffprobe")
    if executable:
        return executable

    try:
        ffmpeg_path = Path(imageio_ffmpeg.get_ffmpeg_exe())
    except (OSError, RuntimeError):
        return None

    for name in ("ffprobe.exe", "ffprobe"):
        candidate = ffmpeg_path.with_name(name)
        if candidate.is_file():
            return str(candidate)
    return None


def _probe_streams(source_path: Path) -> list[dict] | None:
    ffprobe_exe = _find_ffprobe_exe()
    if not ffprobe_exe:
        logger.warning("FFprobe is unavailable; falling back to full transcoding.")
        return None

    command = [
        ffprobe_exe,
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,pix_fmt",
        "-of",
        "json",
        str(source_path),
    ]

    try:
        result = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        streams = json.loads(result.stdout).get("streams", [])
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, AttributeError) as exc:
        logger.warning("FFprobe could not inspect %s; falling back to full transcoding: %s", source_path, exc)
        return None

    return streams if isinstance(streams, list) else None


def _is_browser_compatible(streams: list[dict]) -> bool:
    video_stream = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if not video_stream:
        return False
    if video_stream.get("codec_name") != "h264" or video_stream.get("pix_fmt") != "yuv420p":
        return False

    audio_stream = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    return audio_stream is None or audio_stream.get("codec_name") == "aac"


def _run_ffmpeg(command: list[str], failure_message: str) -> None:
    try:
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip()
        raise VideoTranscodeError(detail or failure_message) from exc
    except OSError as exc:
        raise TranscoderUnavailableError("Bundled FFmpeg executable could not be started.") from exc


def _ensure_output(output_path: Path) -> None:
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise VideoTranscodeError("FFmpeg did not produce a playable MP4.")


def transcode_to_browser_mp4(source_path: Path, output_path: Path) -> None:
    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except (OSError, RuntimeError) as exc:
        raise TranscoderUnavailableError("Bundled FFmpeg executable is unavailable.") from exc

    command = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-tag:v",
        "avc1",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-movflags",
        "+faststart",
        str(output_path),
    ]

    _run_ffmpeg(command, "FFmpeg failed to transcode the uploaded video.")
    _ensure_output(output_path)


def remux_browser_compatible_mp4(source_path: Path, output_path: Path) -> None:
    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except (OSError, RuntimeError) as exc:
        raise TranscoderUnavailableError("Bundled FFmpeg executable is unavailable.") from exc

    command = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        str(output_path),
    ]

    _run_ffmpeg(command, "FFmpeg failed to remux the uploaded video.")
    _ensure_output(output_path)


def prepare_browser_mp4(source_path: Path, output_path: Path) -> None:
    streams = _probe_streams(source_path)
    if streams is not None and _is_browser_compatible(streams):
        logger.info("Remuxing browser-compatible video without re-encoding: %s", source_path)
        remux_browser_compatible_mp4(source_path, output_path)
        return

    transcode_to_browser_mp4(source_path, output_path)
