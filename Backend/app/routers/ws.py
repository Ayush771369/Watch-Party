import json
import logging
from datetime import datetime
from math import isfinite
from typing import Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect  # type: ignore
from pydantic import ValidationError  # type: ignore
from sqlalchemy.exc import SQLAlchemyError  # type: ignore
from sqlalchemy.orm import Session  # type: ignore

from app.database import SessionLocal
from app.models.room import Room, RoomState
from app.schemas import PlaybackUpdate
from app.auth import verify_secret
from app.chat_manager import (
    ChatMessage,
    ChatRoom,
    get_chat_room,
    broadcast_chat_message,
    get_rate_limiter,
    RateLimiter,
)


router = APIRouter()
logger = logging.getLogger(__name__)

# Active WebSocket connections grouped by room_id
_connections: dict[str, set[WebSocket]] = {}

# Track rooms that have been initialized (have at least one connected client)
_initialized_rooms: set[str] = set()

# In-memory room state: nicknames, participants, chat history
_room_data: dict[str, dict] = {}


def _get_room_data(room_id: str) -> dict:
    """Get or initialize in-memory room data."""
    if room_id not in _room_data:
        _room_data[room_id] = {
            "nicknames": {},          # nickname (lowercase) -> websocket
            "participants": [],       # list[{"nickname": str, "role": str, "connected_at": datetime}]
            "chat_history": [],       # list[{"nickname": str, "text": str, "timestamp": datetime}]
        }
    return _room_data[room_id]


def _normalize_nickname(nickname: str) -> str:
    """Normalize nickname: trim whitespace and lowercase for comparison."""
    return nickname.strip().lower()


def _discard_connection(room_id: str, websocket: WebSocket) -> None:
    connections = _connections.get(room_id)
    if connections is None:
        return

    connections.discard(websocket)
    if not connections:
        _connections.pop(room_id, None)


async def _broadcast_json(room_id: str, message: dict, exclude_ws: Optional[WebSocket] = None):
    """Broadcast a JSON message to all WebSocket connections in a room."""
    payload = json.dumps(message)
    for ws in tuple(_connections.get(room_id, set())):
        if ws is exclude_ws:
            continue
        try:
            await ws.send_text(payload)
        except (WebSocketDisconnect, OSError, RuntimeError):
            logger.debug("Removing WebSocket after failed send in room %s", room_id, exc_info=True)
            _discard_connection(room_id, ws)


@router.websocket("/ws/{room_id}")
async def room_websocket(websocket: WebSocket, room_id: str):
    # --- short-lived Session for initial room lookup and state sync ---
    db: Session = SessionLocal()
    connection_registered = False
    initial_sync_complete = False
    try:
        # --- verify room exists before accepting ---
        room = db.query(Room).filter(Room.room_id == room_id).first()
        if not room:
            await websocket.close(code=4004, reason="Room not found")
            return

        await websocket.accept()

        # --- register this connection ---
        if room_id not in _connections:
            _connections[room_id] = set()
        _connections[room_id].add(websocket)
        connection_registered = True

        # --- initialize room data if needed ---
        room_data = _get_room_data(room_id)

        # --- send current state to the newly connected client ---
        state = db.query(RoomState).filter(RoomState.room_id == room_id).first()
        await websocket.send_json({
            "type": "state_sync",
            "playback_position_seconds": state.playback_position_seconds,
            "is_playing": state.is_playing,
        })

        # Send initial participants list and chat history via chat_manager
        chat_room = get_chat_room(room_id)
        await websocket.send_json({
            "type": "chat_history",
            "messages": chat_room.get_history(),
        })
        initial_sync_complete = True
    finally:
        db.close()  # Return connection to pool BEFORE receive loop
        if connection_registered and not initial_sync_complete:
            _discard_connection(room_id, websocket)

    # ==================================----------------------
    # === WebSocket receive loop begins now, with NO active DB connection ===
    # === All database operations will use short-lived Sessions ===
    # === Connection cleanup runs in the finally below ===
    # ==================================----------------------

    # --- WebSocket authentication ---
    try:
        role: Optional[str] = None
        is_authenticated = False
        nickname: Optional[str] = None

        while not is_authenticated:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                await websocket.send_json({"type": "error", "message": "Invalid JSON format"})
                continue

            if not isinstance(data, dict):
                await websocket.send_json({"type": "error", "message": "Expected JSON object"})
                continue

            # Extract host secret if provided
            secret = data.get("secret")
            if secret is None:
                secret = data.get("host_secret")

            if secret is not None and isinstance(secret, str) and secret.strip():
                # Verify host secret against stored hash
                if room.host_secret_hash and verify_secret(secret.strip(), room.host_secret_hash):
                    # Valid host secret → authenticate as host.
                    role = "host"
                    is_authenticated = True
                else:
                    # Invalid host secret → reject authentication.
                    await websocket.close(code=4001, reason="Invalid host secret")
                    return
            else:
                # No host secret → allow viewer access, with no playback-control privileges.
                role = "viewer"
                is_authenticated = True

        # --- send authenticated role to client ---
        await websocket.send_json({
            "type": "auth_response",
            "role": role,
        })

        # --- Nickname setup ---
        max_retries = 5
        retry_count = 0

        while nickname is None and retry_count < max_retries:
            # Request nickname from client
            await websocket.send_json({
                "type": "request_nickname",
                "message": "Please enter a nickname to join the room.",
            })
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                retry_count += 1
                continue

            if not isinstance(data, dict):
                retry_count += 1
                continue

            nickname = data.get("nickname", "")

            # Normalize nickname: trim whitespace
            nickname = nickname.strip() if nickname else ""

            # Validate nickname length (V2 Phase 1: min 1, max 24)
            if not nickname:
                await websocket.send_json({
                    "type": "nickname_error",
                    "message": "Nickname cannot be empty.",
                })
                nickname = None
                retry_count += 1
                continue

            if len(nickname) > 24:
                await websocket.send_json({
                    "type": "nickname_error",
                    "message": "Nickname must be at most 24 characters.",
                })
                nickname = None
                retry_count += 1
                continue

            # Check for duplicate nickname (case-insensitive via normalized form)
            normalized = _normalize_nickname(nickname)
            if normalized in room_data["nicknames"]:
                await websocket.send_json({
                    "type": "nickname_error",
                    "message": f"Nickname '{nickname}' is already taken. Please choose another.",
                })
                nickname = None
                retry_count += 1
                continue

            # Accept the nickname (store normalized form for lookup)
            room_data["nicknames"][normalized] = websocket
            room_data["participants"].append({
                "nickname": nickname,  # Store original trimmed nickname for display
                "role": role,
                "connected_at": datetime.utcnow().isoformat(),
            })

            # Broadcast participant joined to all other clients
            await _broadcast_json(room_id, {
                "type": "participant_joined",
                "nickname": nickname,
                "role": role,
            }, exclude_ws=websocket)

            # Send the current participant list to the newly registered client.
            await websocket.send_json({
                "type": "participants",
                "participants": room_data["participants"],
            })

            # Also send the new participant their own nickname confirmation
            await websocket.send_json({
                "type": "nickname_accepted",
                "nickname": nickname,
            })

        if nickname is None:
            await websocket.send_json({
                "type": "nickname_error",
                "message": "Nickname registration failed after 5 attempts. Reconnecting; please try again.",
            })
            await websocket.close(
                code=4005,
                reason="Nickname registration attempts exhausted",
            )
            return

        # --- process playback update and chat messages ---
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                break

            if not isinstance(data, dict):
                continue

            # Handle chat messages
            if data.get("type") == "chat_message":
                text = data.get("message", "").strip()

                # Rate limiting: max 5 messages per 5-second window per connection
                conn_id = id(websocket)
                current_time = datetime.utcnow().timestamp()
                rate_limiter = get_rate_limiter()
                if not rate_limiter.check_rate_limit(conn_id, current_time):
                    await websocket.send_json({
                        "type": "error",
                        "message": "Rate limit exceeded. Maximum 5 messages per 5 seconds.",
                    })
                    continue

                # Validate message is not empty after trimming
                if not text:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Message cannot be empty.",
                    })
                    continue

                # Validate message length (max 500 characters)
                if len(text) > 500:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Message must be at most 500 characters.",
                    })
                    continue

                # Use the authenticated nickname and role from the session
                # Nickname is guaranteed to be set at this point (completed nickname setup above)
                effective_nickname = nickname
                effective_role = role

                # Create chat message with server-generated ID and timestamp
                chat_msg = ChatMessage(nickname=effective_nickname, role=effective_role, message=text)

                # Add to chat room history
                room_chat = get_chat_room(room_id)
                room_chat.add_message(chat_msg)

                # Broadcast to all clients in the room (including sender)
                await broadcast_chat_message(room_id, {
                    "type": "chat_message",
                    "id": chat_msg.id,
                    "nickname": chat_msg.nickname,
                    "role": chat_msg.role,
                    "message": chat_msg.message,
                    "timestamp": chat_msg.timestamp.isoformat(),
                }, exclude_ws=None)  # Include sender

                continue

            # Handle playback_update messages
            if data.get("type") == "playback_update":
                # Only host can control playback - verify role
                if role != "host":
                    # Send error to client, but don't break the connection
                    await websocket.send_json({
                        "type": "error",
                        "message": "Only the host can control playback.",
                    })
                    continue

                try:
                    update = PlaybackUpdate.model_validate(data)
                except ValidationError:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Invalid playback update. Provide a play, pause, or seek action and a finite non-negative position.",
                    })
                    continue

                if not isfinite(update.playback_position_seconds):
                    await websocket.send_json({
                        "type": "error",
                        "message": "Playback position must be finite.",
                    })
                    continue

                commit_db: Session = SessionLocal()
                try:
                    db_state = commit_db.query(RoomState).filter(
                        RoomState.room_id == room_id
                    ).with_for_update().first()
                    if db_state is None:
                        await websocket.send_json({
                            "type": "error",
                            "message": "Playback state was not found for this room.",
                        })
                        continue

                    if update.action == "play":
                        db_state.is_playing = True
                    elif update.action == "pause":
                        db_state.is_playing = False
                    db_state.playback_position_seconds = update.playback_position_seconds
                    db_state.last_updated_at = datetime.utcnow()
                    broadcast = {
                        "type": "state_sync",
                        "playback_position_seconds": db_state.playback_position_seconds,
                        "is_playing": db_state.is_playing,
                    }
                    commit_db.commit()
                except SQLAlchemyError:
                    commit_db.rollback()
                    logger.exception("Failed to persist playback update for room %s", room_id)
                    await websocket.send_json({
                        "type": "error",
                        "message": "Playback update could not be saved.",
                    })
                    continue
                finally:
                    commit_db.close()

                await _broadcast_json(room_id, broadcast, exclude_ws=websocket)
    finally:
        # Remove this connection from the room's active set on any exit
        # (disconnect, exception, clean return, or WebSocketDisconnect).
        # discard() removes only this socket; other active connections are untouched.
        _discard_connection(room_id, websocket)

        # Clean up this connection's nickname and participant registration.
        # Only entries belonging to this exact WebSocket are removed; other
        # connections' nicknames and participants are untouched. If this socket
        # never registered a nickname, nothing is broadcast.
        room_data = _room_data.get(room_id)
        if room_data:
            nickname_to_remove = None
            for normalized_nick, ws in list(room_data["nicknames"].items()):
                if ws is websocket:
                    nickname_to_remove = normalized_nick
                    break

            if nickname_to_remove is not None:
                # Remove only this socket's nickname entry.
                del room_data["nicknames"][nickname_to_remove]

                # Remove the matching participant record (match by normalized nickname).
                left_nickname = nickname_to_remove
                for i, participant in enumerate(room_data["participants"]):
                    if _normalize_nickname(participant["nickname"]) == nickname_to_remove:
                        left_nickname = participant["nickname"]
                        room_data["participants"].pop(i)
                        break

                # Notify remaining clients. Never let broadcast failures mask
                # the original disconnect/exception.
                try:
                    await _broadcast_json(
                        room_id,
                        {
                            "type": "participant_left",
                            "nickname": left_nickname,
                        },
                        exclude_ws=websocket,
                    )
                except Exception:
                    pass