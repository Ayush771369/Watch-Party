from datetime import datetime

from sqlalchemy import Column, DateTime, String, Text  # type: ignore

from app.database import Base


class UploadJob(Base):
    __tablename__ = "upload_jobs"

    job_id = Column(String, primary_key=True, index=True)
    filename = Column(String, nullable=False)
    status = Column(String, nullable=False, default="queued", index=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
