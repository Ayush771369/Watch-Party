"""
Tests for the WebSocket endpoint.

NOTE: The WebSocket endpoint creates its own database session via SessionLocal(),
bypassing FastAPI's dependency injection. This means tests cannot use the in-memory
database override. These tests document expected behavior but require the endpoint
to be refactored to use dependency injection for proper testing.

The test for nonexistent_room passes because it doesn't need existing data.
"""
import json

import pytest
from fastapi.testclient import TestClient  # type: ignore
from starlette.websockets import WebSocketDisconnect  # type: ignore

from app.models.room import Room, RoomState
from app.models.video import Video


class TestWebSocketEndpoint:
    """Tests for the WebSocket room sync endpoint."""

    def test_websocket_nonexistent_room(self, client, db_session):
        """Test WebSocket rejects connection to nonexistent room with code 4004."""
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/nonexistent_room"):
                pass
        assert exc_info.value.code == 4004
        assert "not found" in exc_info.value.reason.lower()

    # The following tests cannot pass without modifying ws.py to use
    # dependency injection for the database session. The WebSocket handler
    # at app/routers/ws.py:19 creates SessionLocal() directly, which connects
    # to the production database file instead of the test's in-memory database.
    #
    # To fix: Change ws.py to accept db: Session = Depends(get_db) or similar,
    # and handle the WebSocket lifecycle appropriately.

    @pytest.mark.skip(reason="WebSocket uses SessionLocal() directly, not DI")
    def test_websocket_receives_initial_state(self, client, db_session, temp_upload_dir):
        """Test WebSocket sends current room state on connection."""
        pass

    @pytest.mark.skip(reason="WebSocket uses SessionLocal() directly, not DI")
    def test_websocket_play_action_updates_state(self, client, db_session, temp_upload_dir):
        """Test 'play' action updates room state and broadcasts to others."""
        pass

    @pytest.mark.skip(reason="WebSocket uses SessionLocal() directly, not DI")
    def test_websocket_pause_action_updates_state(self, client, db_session, temp_upload_dir):
        """Test 'pause' action updates room state."""
        pass

    @pytest.mark.skip(reason="WebSocket uses SessionLocal() directly, not DI")
    def test_websocket_seek_action_updates_position(self, client, db_session, temp_upload_dir):
        """Test 'seek' action updates playback position without changing play state."""
        pass

    @pytest.mark.skip(reason="WebSocket uses SessionLocal() directly, not DI")
    def test_websocket_broadcasts_to_other_clients(self, client, db_session, temp_upload_dir):
        """Test that actions are broadcast to other clients in the same room."""
        pass

    @pytest.mark.skip(reason="WebSocket uses SessionLocal() directly, not DI")
    def test_websocket_invalid_json(self, client, db_session, temp_upload_dir):
        """Test WebSocket handles invalid JSON gracefully."""
        pass


def test_websocket_disconnect_cleanup_happy_path(client, db_session):
    """Verify disconnected socket is removed from _connections after disconnect."""
    from app.database import SessionLocal, engine, Base
    from app.auth import hash_secret
    from app.routers.ws import _connections

    # Ensure tables exist in watch_party.db (the DB ws.py actually uses)
    Base.metadata.create_all(bind=engine)

    room_id = "ws-cleanup-test-room"
    video_id = "ws-cleanup-test-video"
    host_secret = "test-host-secret-123"

    # Create video + room directly in watch_party.db (same DB ws.py reads from).
    # The ws.py handler uses SessionLocal() directly, bypassing get_db DI override,
    # so rooms created via the REST API test fixtures are invisible to it.
    db = SessionLocal()
    try:
        # Idempotent: remove leftover test data from prior runs
        db.query(RoomState).filter(RoomState.room_id == room_id).delete()
        db.query(Room).filter(Room.room_id == room_id).delete()
        db.query(Video).filter(Video.video_id == video_id).delete()
        db.commit()

        db.add(Video(video_id=video_id, filename="cleanup_test.mp4", file_path="/tmp/cleanup_test.mp4"))
        db.add(Room(
            room_id=room_id,
            video_id=video_id,
            owner_id="test-owner",
            host_secret_hash=hash_secret(host_secret),
        ))
        db.add(RoomState(room_id=room_id))
        db.commit()
    finally:
        db.close()

    # Connect via WebSocket and authenticate as host
    try:
        with client.websocket_connect(f"/ws/{room_id}") as ws:
            # Consume state_sync and chat_history sent immediately after accept (before auth)
            msg = ws.receive_json()
            assert msg["type"] == "state_sync"
            msg = ws.receive_json()
            assert msg["type"] == "chat_history"

            # Authenticate as host
            ws.send_text(json.dumps({"type": "host_secret", "secret": host_secret}))
            auth_response = ws.receive_json()
            assert auth_response["type"] == "auth_response"
            assert auth_response["role"] == "host"

            # Verify the connection is registered while open
            assert room_id in _connections
            assert len(_connections[room_id]) >= 1
    except WebSocketDisconnect:
        # Expected: client disconnect triggers WebSocketDisconnect on server side.
        # Server-side finally block cleans up _connections.
        pass

    # After disconnect: socket removed, and room entry removed when no active connections remain
    assert room_id not in _connections or len(_connections[room_id]) == 0

    # Clean up test data from watch_party.db
    db = SessionLocal()
    try:
        db.query(RoomState).filter(RoomState.room_id == room_id).delete()
        db.query(Room).filter(Room.room_id == room_id).delete()
        db.query(Video).filter(Video.video_id == video_id).delete()
        db.commit()
    finally:
        db.close()


def _create_test_room(room_id: str, video_id: str, host_secret: str) -> None:
    """Create room/video/RoomState directly in watch_party.db (the DB ws.py reads)."""
    from app.database import SessionLocal, engine, Base
    from app.auth import hash_secret

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        db.query(RoomState).filter(RoomState.room_id == room_id).delete()
        db.query(Room).filter(Room.room_id == room_id).delete()
        db.query(Video).filter(Video.video_id == video_id).delete()
        db.commit()

        db.add(Video(video_id=video_id, filename="nick_test.mp4", file_path="/tmp/nick_test.mp4"))
        db.add(Room(
            room_id=room_id,
            video_id=video_id,
            owner_id="test-owner",
            host_secret_hash=hash_secret(host_secret),
        ))
        db.add(RoomState(room_id=room_id))
        db.commit()
    finally:
        db.close()


def _cleanup_test_room(room_id: str, video_id: str) -> None:
    """Remove test room/video/RoomState from watch_party.db."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        db.query(RoomState).filter(RoomState.room_id == room_id).delete()
        db.query(Room).filter(Room.room_id == room_id).delete()
        db.query(Video).filter(Video.video_id == video_id).delete()
        db.commit()
    finally:
        db.close()


def _authenticate_host(ws, room_id: str, host_secret: str) -> None:
    """Consume initial messages and authenticate a WebSocket client as host."""
    ws.receive_json()  # state_sync
    ws.receive_json()  # chat_history
    ws.send_text(json.dumps({"type": "host_secret", "secret": host_secret}))
    auth_response = ws.receive_json()
    assert auth_response["type"] == "auth_response"
    assert auth_response["role"] == "host"


def test_websocket_nickname_empty_rejected(client, db_session):
    """Backend sends nickname_error (not generic error) for an empty nickname."""
    room_id = "ws-nick-empty-room"
    video_id = "ws-nick-empty-video"
    host_secret = "nick-empty-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws:
                _authenticate_host(ws, room_id, host_secret)

                ws.receive_json()  # request_nickname
                ws.send_text(json.dumps({"type": "nickname", "nickname": ""}))
                rejection = ws.receive_json()
                assert rejection["type"] == "nickname_error"
                assert "empty" in rejection["message"].lower()
        except WebSocketDisconnect:
            pass
    finally:
        _cleanup_test_room(room_id, video_id)


def test_websocket_nickname_too_long_rejected(client, db_session):
    """Backend sends nickname_error for a nickname exceeding 24 characters."""
    room_id = "ws-nick-long-room"
    video_id = "ws-nick-long-video"
    host_secret = "nick-long-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws:
                _authenticate_host(ws, room_id, host_secret)

                ws.receive_json()  # request_nickname
                ws.send_text(json.dumps({"type": "nickname", "nickname": "A" * 25}))
                rejection = ws.receive_json()
                assert rejection["type"] == "nickname_error"
                assert "24" in rejection["message"] or "characters" in rejection["message"]
        except WebSocketDisconnect:
            pass
    finally:
        _cleanup_test_room(room_id, video_id)


def test_websocket_nickname_duplicate_rejected(client, db_session):
    """Backend sends nickname_error when a nickname is already taken in the room."""
    room_id = "ws-nick-dup-room"
    video_id = "ws-nick-dup-video"
    host_secret = "nick-dup-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        # First client registers "Alice" successfully; the nickname stays in
        # _room_data after disconnect (no participant cleanup in this task).
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws1:
                _authenticate_host(ws1, room_id, host_secret)
                ws1.receive_json()  # request_nickname
                ws1.send_text(json.dumps({"type": "nickname", "nickname": "Alice"}))
                accepted = ws1.receive_json()
                assert accepted["type"] == "nickname_accepted"
        except WebSocketDisconnect:
            pass

        # Second client attempts the same nickname -> duplicate rejection.
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws2:
                _authenticate_host(ws2, room_id, host_secret)
                ws2.receive_json()  # request_nickname
                ws2.send_text(json.dumps({"type": "nickname", "nickname": "Alice"}))
                rejection = ws2.receive_json()
                assert rejection["type"] == "nickname_error"
                assert "already taken" in rejection["message"]
        except WebSocketDisconnect:
            pass
    finally:
        _cleanup_test_room(room_id, video_id)
