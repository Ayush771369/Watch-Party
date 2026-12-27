import logging
import os
import shutil
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status  # type: ignore
from sqlalchemy.exc import SQLAlchemyError  # type: ignore
from sqlalchemy.orm import Session  # type: ignore

from app.config import ALLOWED_CONTENT_TYPES, UPLOAD_DIR
from app.database import get_db
from app.models.upload_job import UploadJob
from app.schemas import UploadAcceptedResponse, UploadJobStatusResponse
from app.storage import generate_video_id, remove_upload_artifacts
from app.video_tasks import process_video_upload

router = APIRouter(prefix="/videos", tags=["videos"])
logger = logging.getLogger(__name__)


def enqueue_video_processing(job_id: str, filename: str, source_path: Path, output_path: Path) -> None:
    process_video_upload.delay(job_id, filename, str(source_path), str(output_path))


@router.post("/upload", response_model=UploadAcceptedResponse, status_code=status.HTTP_202_ACCEPTED)
async def upload_video(file: UploadFile, db: Session = Depends(get_db)):
    # --- validate that a file was actually sent ---
    if not file.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No filename provided.",
        )

    # --- validate MIME type ---
    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Content type '{file.content_type}' is not allowed. "
                   f"Accepted types: {', '.join(sorted(ALLOWED_CONTENT_TYPES))}",
        )

    # --- generate id & build destination path ---
    video_id = generate_video_id()
    source_path = UPLOAD_DIR / f"{video_id}.upload"
    dest_path = UPLOAD_DIR / f"{video_id}.mp4"

    # --- stream file to disk ---
    try:
        with source_path.open("wb") as buf:
            shutil.copyfileobj(file.file, buf)
    except OSError as exc:
        remove_upload_artifacts(source_path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save video: {exc}",
        )
    finally:
        await file.close()

    # --- get file size and reject zero-length files ---
    file_size = os.path.getsize(source_path)
    if file_size == 0:
        remove_upload_artifacts(source_path)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Zero-length files are not allowed.",
        )

    try:
        db.add(UploadJob(job_id=video_id, filename=file.filename, status="queued"))
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        remove_upload_artifacts(source_path)
        logger.exception("Failed to create upload job for video %s", video_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The uploaded video could not be queued for processing.",
        ) from exc

    try:
        enqueue_video_processing(video_id, file.filename, source_path, dest_path)
    except Exception as exc:
        logger.exception("Failed to enqueue upload job %s.", video_id)
        remove_upload_artifacts(source_path)
        try:
            job = db.get(UploadJob, video_id)
            if job is not None:
                job.status = "failed"
                job.error = "Video processing could not be queued."
                job.updated_at = datetime.utcnow()
                db.commit()
        except SQLAlchemyError:
            db.rollback()
            logger.exception("Failed to record enqueue error for upload job %s.", video_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Video processing is temporarily unavailable.",
        ) from exc

    return UploadAcceptedResponse(job_id=video_id, filename=file.filename, status="queued")


@router.get("/upload/{job_id}", response_model=UploadJobStatusResponse)
def get_upload_status(job_id: str, db: Session = Depends(get_db)):
    job = db.query(UploadJob).filter(UploadJob.job_id == job_id).first()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Upload job '{job_id}' was not found.",
        )

    return UploadJobStatusResponse(
        job_id=job.job_id,
        filename=job.filename,
        status=job.status,
        video_id=job.job_id if job.status == "completed" else None,
        error=job.error,
    )
