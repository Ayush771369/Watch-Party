import json
import subprocess
from types import SimpleNamespace

import imageio_ffmpeg
import pytest

from app import video_tasks, video_transcoder
from app.models.video import Video
from app.models.upload_job import UploadJob
from app.video_transcoder import VideoTranscodeError


def run_upload_job_inline(monkeypatch, db_session):
    from app.routers import upload as upload_router

    def enqueue_inline(job_id, filename, source_path, output_path):
        monkeypatch.setattr(video_tasks, "SessionLocal", lambda: db_session)
        video_tasks.process_video_upload.run(
            job_id,
            filename,
            str(source_path),
            str(output_path),
        )

    monkeypatch.setattr(upload_router, "enqueue_video_processing", enqueue_inline)


def test_ffprobe_streams_are_parsed_for_compatibility(monkeypatch, tmp_path):
    source_path = tmp_path / "compatible.mp4"
    source_path.write_bytes(b"placeholder")
    expected_streams = [
        {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p"},
        {"codec_type": "audio", "codec_name": "aac"},
    ]

    monkeypatch.setattr(video_transcoder, "_find_ffprobe_exe", lambda: "ffprobe-test")

    def fake_run(command, **kwargs):
        assert command[0] == "ffprobe-test"
        assert command[1:3] == ["-v", "error"]
        assert command[-1] == str(source_path)
        return SimpleNamespace(stdout=json.dumps({"streams": expected_streams}))

    monkeypatch.setattr(video_transcoder.subprocess, "run", fake_run)

    assert video_transcoder._probe_streams(source_path) == expected_streams
    assert video_transcoder._is_browser_compatible(expected_streams)


def test_browser_compatibility_requires_h264_yuv420p_and_aac():
    assert not video_transcoder._is_browser_compatible(
        [
            {"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p"},
            {"codec_type": "audio", "codec_name": "aac"},
        ]
    )
    assert not video_transcoder._is_browser_compatible(
        [
            {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv444p"},
            {"codec_type": "audio", "codec_name": "aac"},
        ]
    )
    assert not video_transcoder._is_browser_compatible(
        [
            {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p"},
            {"codec_type": "audio", "codec_name": "mp3"},
        ]
    )


def test_upload_remuxes_browser_compatible_video_without_reencoding(
    client, db_session, monkeypatch, temp_upload_dir, tmp_path
):
    from app.routers import upload as upload_router

    monkeypatch.setattr(upload_router, "UPLOAD_DIR", temp_upload_dir)
    run_upload_job_inline(monkeypatch, db_session)
    source_path = tmp_path / "compatible-source.mkv"
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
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
            "libx264",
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
    monkeypatch.setattr(
        video_transcoder,
        "_probe_streams",
        lambda _: [
            {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p"},
            {"codec_type": "audio", "codec_name": "aac"},
        ],
    )

    def fail_reencoding(*_):
        raise AssertionError("Browser-compatible video should be remuxed, not re-encoded.")

    monkeypatch.setattr(video_transcoder, "transcode_to_browser_mp4", fail_reencoding)

    response = client.post(
        "/videos/upload",
        files={"file": ("compatible.mkv", source_path.read_bytes(), "video/x-matroska")},
    )

    assert response.status_code == 202
    result = response.json()
    assert result["status"] == "queued"
    assert result["filename"] == "compatible.mkv"
    video = db_session.query(Video).filter_by(video_id=result["job_id"]).one()
    remuxed_path = temp_upload_dir / f"{result['job_id']}.mp4"
    assert video.file_path == str(remuxed_path)
    assert remuxed_path.is_file()
    assert list(temp_upload_dir.iterdir()) == [remuxed_path]
    job = db_session.query(UploadJob).filter_by(job_id=result["job_id"]).one()
    assert job.status == "completed"
    status_response = client.get(f"/videos/upload/{result['job_id']}")
    assert status_response.json()["video_id"] == result["job_id"]


def test_upload_converts_hevc_video_to_browser_compatible_mp4(
    client, db_session, monkeypatch, temp_upload_dir, tmp_path
):
    from app.routers import upload as upload_router

    monkeypatch.setattr(upload_router, "UPLOAD_DIR", temp_upload_dir)
    run_upload_job_inline(monkeypatch, db_session)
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

    assert response.status_code == 202
    result = response.json()
    assert result["filename"] == "sample.mkv"

    video = db_session.query(Video).filter_by(video_id=result["job_id"]).one()
    converted_path = temp_upload_dir / f"{result['job_id']}.mp4"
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
    monkeypatch.setattr(video_tasks, "SessionLocal", lambda: db_session)

    def fail_transcoding(source_path, output_path):
        output_path.write_bytes(b"partial output")
        raise VideoTranscodeError("bad media")

    monkeypatch.setattr(upload_router, "enqueue_video_processing", lambda *_: None)
    monkeypatch.setattr(video_tasks, "prepare_browser_mp4", fail_transcoding)
    response = client.post(
        "/videos/upload",
        files={"file": ("broken.mp4", b"not a video", "video/mp4")},
    )

    assert response.status_code == 202
    job_id = response.json()["job_id"]
    queued_status = client.get(f"/videos/upload/{job_id}")
    assert queued_status.json()["status"] == "queued"

    with pytest.raises(VideoTranscodeError):
        video_tasks.process_video_upload.run(
            job_id,
            "broken.mp4",
            str(temp_upload_dir / f"{job_id}.upload"),
            str(temp_upload_dir / f"{job_id}.mp4"),
        )

    failed_status = client.get(f"/videos/upload/{job_id}")
    assert failed_status.json()["status"] == "failed"
    assert failed_status.json()["error"]
    assert list(temp_upload_dir.iterdir()) == []
    assert db_session.query(Video).count() == 0


def test_upload_queue_failure_cleans_source_and_records_failure(
    client, db_session, monkeypatch, temp_upload_dir
):
    from app.routers import upload as upload_router

    monkeypatch.setattr(upload_router, "UPLOAD_DIR", temp_upload_dir)

    def fail_enqueue(*_):
        raise ConnectionError("Redis unavailable")

    monkeypatch.setattr(upload_router, "enqueue_video_processing", fail_enqueue)
    response = client.post(
        "/videos/upload",
        files={"file": ("sample.mp4", b"video bytes", "video/mp4")},
    )

    assert response.status_code == 503
    job = db_session.query(UploadJob).one()
    assert job.status == "failed"
    assert job.error
    assert list(temp_upload_dir.iterdir()) == []
