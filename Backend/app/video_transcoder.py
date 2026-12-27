import subprocess
from pathlib import Path

import imageio_ffmpeg


class VideoTranscodeError(Exception):
    """Raised when FFmpeg cannot decode or transcode an uploaded video."""


class TranscoderUnavailableError(Exception):
    """Raised when the bundled FFmpeg executable cannot be started."""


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

    try:
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip()
        raise VideoTranscodeError(detail or "FFmpeg failed to transcode the uploaded video.") from exc
    except OSError as exc:
        raise TranscoderUnavailableError("Bundled FFmpeg executable could not be started.") from exc

    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise VideoTranscodeError("FFmpeg did not produce a playable MP4.")
