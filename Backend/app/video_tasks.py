import logging
from datetime import datetime
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError  # type: ignore

from app.celery_app import celery_app
from app.database import SessionLocal
from app.models.upload_job import UploadJob
from app.models.video import Video
from app.storage import remove_upload_artifacts
from app.video_transcoder import (
    TranscoderUnavailableError,
    VideoTranscodeError,
    prepare_browser_mp4,
)

logger = logging.getLogger(__name__)


def _record_failure(db, job_id: str, message: str) -> None:
    try:
        db.rollback()
        job = db.get(UploadJob, job_id)
        if job is None:
            return
        job.status = "failed"
        job.error = message
        job.updated_at = datetime.utcnow()
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        logger.exception("Could not save failed status for upload job %s", job_id)


@celery_app.task(name="app.video_tasks.process_video_upload")
def process_video_upload(job_id: str, filename: str, source_path: str, output_path: str) -> None:
    db = SessionLocal()
    source = Path(source_path)
    output = Path(output_path)

    try:
        job = db.get(UploadJob, job_id)
        if job is None:
            raise RuntimeError(f"Upload job {job_id} does not exist.")
        if job.status == "completed":
            remove_upload_artifacts(source)
            return

        job.status = "processing"
        job.error = None
        job.updated_at = datetime.utcnow()
        db.commit()

        prepare_browser_mp4(source, output)
        file_size = output.stat().st_size
        db.add(
            Video(
                video_id=job_id,
                filename=filename,
                file_path=str(output),
                file_size_bytes=file_size,
            )
        )
        job.status = "completed"
        job.error = None
        job.updated_at = datetime.utcnow()
        db.commit()
        remove_upload_artifacts(source)
    except VideoTranscodeError as exc:
        logger.warning("Uploaded video could not be processed for job %s: %s", job_id, exc)
        remove_upload_artifacts(source, output)
        _record_failure(
            db,
            job_id,
            "The uploaded video could not be decoded or converted for browser playback.",
        )
        raise
    except TranscoderUnavailableError:
        logger.exception("FFmpeg is unavailable while processing upload job %s.", job_id)
        remove_upload_artifacts(source, output)
        _record_failure(db, job_id, "Video processing is temporarily unavailable.")
        raise
    except SQLAlchemyError:
        logger.exception("Database error while processing upload job %s.", job_id)
        remove_upload_artifacts(source, output)
        _record_failure(db, job_id, "The processed video could not be registered.")
        raise
    except Exception:
        logger.exception("Unexpected error while processing upload job %s.", job_id)
        remove_upload_artifacts(source, output)
        _record_failure(db, job_id, "An unexpected error occurred while processing the upload.")
        raise
    finally:
        db.close()
