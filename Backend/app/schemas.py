from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field  # type: ignore


# --- Video Schemas ---

class UploadAcceptedResponse(BaseModel):
    job_id: str
    filename: str
    status: Literal["queued"]


class UploadJobStatusResponse(BaseModel):
    job_id: str
    filename: str
    status: Literal["queued", "processing", "completed", "failed"]
    video_id: str | None = None
    error: str | None = None


# --- Room Schemas ---

class RoomCreateRequest(BaseModel):
    video_id: str
    owner_id: str
    host_secret: str  # plain secret; backend stores only the bcrypt hash


class RoomStateResponse(BaseModel):
    playback_position_seconds: float
    is_playing: bool
    last_updated_at: datetime

    class Config:
        from_attributes = True


class RoomResponse(BaseModel):
    room_id: str
    video_id: str
    owner_id: str
    created_at: datetime
    room_link: str
    state: RoomStateResponse

    class Config:
        from_attributes = True


# --- WebSocket Schemas ---

class PlaybackUpdate(BaseModel):
    """Message sent over WebSocket to sync playback state."""
    action: Literal["play", "pause", "seek"]
    playback_position_seconds: float = Field(ge=0, allow_inf_nan=False)
