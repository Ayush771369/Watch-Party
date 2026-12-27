import logging
import os
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status  # type: ignore
from sqlalchemy.exc import SQLAlchemyError  # type: ignore
from sqlalchemy.orm import Session  # type: ignore
from starlette.concurrency import run_in_threadpool  # type: ignore

from app.config import ALLOWED_CONTENT_TYPES, UPLOAD_DIR
from app.database import get_db
from app.schemas import UploadResponse
from app.storage import generate_video_id, save_video_record
from app.video_transcoder import TranscoderUnavailableError, VideoTranscodeError, transcode_to_browser_mp4

router = APIRouter(prefix="/videos", tags=["videos"])
logger = logging.getLogger(__name__)


def _remove_upload_artifacts(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Failed to remove upload artifact %s", path)


@router.post("/upload", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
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
        _remove_upload_artifacts(source_path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save video: {exc}",
        )
    finally:
        await file.close()

    # --- get file size and reject zero-length files ---
    file_size = os.path.getsize(source_path)
    if file_size == 0:
        # Clean up the empty file
        _remove_upload_artifacts(source_path)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Zero-length files are not allowed.",
        )

    try:
        await run_in_threadpool(transcode_to_browser_mp4, source_path, dest_path)
    except VideoTranscodeError as exc:
        logger.warning("Uploaded video could not be transcoded: %s", exc)
        _remove_upload_artifacts(source_path, dest_path)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The uploaded video could not be decoded or converted for browser playback.",
        ) from exc
    except TranscoderUnavailableError as exc:
        logger.exception("FFmpeg is unavailable while processing an uploaded video.")
        _remove_upload_artifacts(source_path, dest_path)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Video processing is temporarily unavailable.",
        ) from exc

    _remove_upload_artifacts(source_path)
    file_size = os.path.getsize(dest_path)

    # --- persist the record to database ---
    try:
        save_video_record(db, video_id, file.filename, dest_path, file_size)
    except SQLAlchemyError as exc:
        _remove_upload_artifacts(dest_path)
        logger.exception("Failed to store upload record for video %s", video_id)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="The converted video could not be registered.",
        ) from exc

    return UploadResponse(video_id=video_id, filename=file.filename)
