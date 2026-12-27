import subprocess

import imageio_ffmpeg

from app.models.video import Video
from app.video_transcoder import VideoTranscodeError


def test_upload_converts_hevc_video_to_browser_compatible_mp4(
    client, db_session, monkeypatch, temp_upload_dir, tmp_path
):
    from app.routers import upload as upload_router

    monkeypatch.setattr(upload_router, "UPLOAD_DIR", temp_upload_dir)
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    source_path = tmp_path / "hevc-source.mkv"
    subprocess.run(
        [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100",
            "-t",
            "1",
            "-c:v",
            "libx265",
            "-x265-params",
            "log-level=error",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(source_path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )

    response = client.post(
        "/videos/upload",
        files={"file": ("sample.mkv", source_path.read_bytes(), "video/x-matroska")},
    )

    assert response.status_code == 201
    result = response.json()
    assert result["filename"] == "sample.mkv"

    video = db_session.query(Video).filter_by(video_id=result["video_id"]).one()
    converted_path = temp_upload_dir / f"{result['video_id']}.mp4"
    assert video.file_path == str(converted_path)
    assert converted_path.is_file()
    assert video.file_size_bytes == converted_path.stat().st_size
    assert list(temp_upload_dir.iterdir()) == [converted_path]

    decode_result = subprocess.run(
        [
            ffmpeg_exe,
            "-hide_banner",
            "-i",
            str(converted_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-f",
            "null",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Video: h264" in decode_result.stderr
    assert "Audio: aac" in decode_result.stderr


def test_upload_rejects_untranscodable_video_and_cleans_files(
    client, db_session, monkeypatch, temp_upload_dir
):
    from app.routers import upload as upload_router

    monkeypatch.setattr(upload_router, "UPLOAD_DIR", temp_upload_dir)

    def fail_transcoding(source_path, output_path):
        output_path.write_bytes(b"partial output")
        raise VideoTranscodeError("bad media")

    monkeypatch.setattr(upload_router, "transcode_to_browser_mp4", fail_transcoding)
    response = client.post(
        "/videos/upload",
        files={"file": ("broken.mp4", b"not a video", "video/mp4")},
    )

    assert response.status_code == 422
    assert list(temp_upload_dir.iterdir()) == []
    assert db_session.query(Video).count() == 0
