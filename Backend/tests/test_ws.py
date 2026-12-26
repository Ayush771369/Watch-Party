"""
Tests for the WebSocket endpoint.

NOTE: The WebSocket endpoint creates its own database session via SessionLocal(),
bypassing FastAPI's dependency injection. This means tests cannot use the in-memory
database override. These tests document expected behavior but require the endpoint
to be refactored to use dependency injection for proper testing.

The test for nonexistent_room passes because it doesn't need existing data.
"""
import asyncio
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
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws1:
                _authenticate_host(ws1, room_id, host_secret)
                ws1.receive_json()  # request_nickname
                ws1.send_text(json.dumps({"type": "nickname", "nickname": "Alice"}))
                participants = ws1.receive_json()
                assert participants["type"] == "participants"
                accepted = ws1.receive_json()
                assert accepted["type"] == "nickname_accepted"
                # Keep Alice connected while the second client tests uniqueness.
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


def test_websocket_nickname_attempts_exhausted_close_connection(client, db_session):
    """Exhausting nickname retries sends a terminal error and closes the socket."""
    room_id = "ws-nick-retries-room"
    video_id = "ws-nick-retries-video"
    host_secret = "nick-retries-secret"

    _create_test_room(room_id, video_id, host_secret)
    exhaustion_verified = False
    try:
        try:
            with client.websocket_connect(f"/ws/{room_id}") as first:
                _authenticate_host(first, room_id, host_secret)
                first.receive_json()  # request_nickname
                first.send_text(json.dumps({"type": "nickname", "nickname": "Taken"}))
                assert first.receive_json()["type"] == "participants"
                assert first.receive_json()["type"] == "nickname_accepted"

                with client.websocket_connect(f"/ws/{room_id}") as second:
                    _authenticate_host(second, room_id, host_secret)
                    for attempt in range(5):
                        assert second.receive_json()["type"] == "request_nickname"
                        second.send_text(json.dumps({"type": "nickname", "nickname": "Taken"}))
                        rejection = second.receive_json()
                        assert rejection["type"] == "nickname_error"
                        assert "already taken" in rejection["message"]

                        if attempt == 4:
                            terminal_error = second.receive_json()
                            assert terminal_error["type"] == "nickname_error"
                            assert "5 attempts" in terminal_error["message"]
                            with pytest.raises(WebSocketDisconnect) as exc_info:
                                second.receive_json()
                            assert exc_info.value.code == 4005
                            exhaustion_verified = True
        except WebSocketDisconnect:
            assert exhaustion_verified
    finally:
        _cleanup_test_room(room_id, video_id)


def _register_nickname(ws, nickname: str) -> None:
    """Complete the nickname handshake and consume its direct responses."""
    ws.receive_json()  # request_nickname
    ws.send_text(json.dumps({"type": "nickname", "nickname": nickname}))
    participants = ws.receive_json()
    assert participants["type"] == "participants"
    accepted = ws.receive_json()
    assert accepted["type"] == "nickname_accepted"
    assert accepted["nickname"] == nickname


def test_websocket_playback_updates_persist_and_broadcast(client, db_session, monkeypatch):
    """Host playback updates persist and sync to another registered client."""
    from app.database import SessionLocal
    from sqlalchemy.exc import SQLAlchemyError

    room_id = "ws-playback-sync-room"
    video_id = "ws-playback-sync-video"
    host_secret = "playback-sync-secret"

    _create_test_room(room_id, video_id, host_secret)
    playback_verified = False
    try:
        try:
            with client.websocket_connect(f"/ws/{room_id}") as host:
                _authenticate_host(host, room_id, host_secret)
                _register_nickname(host, "Host")

                with client.websocket_connect(f"/ws/{room_id}") as viewer:
                    initial_state = viewer.receive_json()
                    assert initial_state["type"] == "state_sync"
                    assert initial_state["playback_position_seconds"] == 0
                    assert initial_state["is_playing"] is False
                    viewer.receive_json()  # chat_history
                    viewer.send_text(json.dumps({}))
                    assert viewer.receive_json()["type"] == "auth_response"
                    _register_nickname(viewer, "Viewer")
                    assert host.receive_json()["type"] == "participant_joined"

                    with client.websocket_connect(f"/ws/{room_id}") as second_host:
                        _authenticate_host(second_host, room_id, host_secret)
                        _register_nickname(second_host, "SecondHost")
                        assert host.receive_json()["type"] == "participant_joined"
                        assert viewer.receive_json()["type"] == "participant_joined"

                        host.send_text(json.dumps({
                            "type": "playback_update",
                            "action": "resume",
                            "playback_position_seconds": 4.0,
                        }))
                        assert host.receive_json()["type"] == "error"

                        host.send_text(json.dumps({
                            "type": "playback_update",
                            "action": "seek",
                            "playback_position_seconds": -1.0,
                        }))
                        assert host.receive_json()["type"] == "error"

                        class FailingPlaybackSession:
                            def query(self, *_args):
                                raise SQLAlchemyError("simulated persistence failure")

                            def rollback(self):
                                pass

                            def close(self):
                                pass

                        with monkeypatch.context() as patch_context:
                            patch_context.setattr(
                                "app.routers.ws.SessionLocal",
                                lambda: FailingPlaybackSession(),
                            )
                            host.send_text(json.dumps({
                                "type": "playback_update",
                                "action": "seek",
                                "playback_position_seconds": 8.0,
                            }))
                            persistence_error = host.receive_json()
                            assert persistence_error["type"] == "error"
                            assert "could not be saved" in persistence_error["message"]

                        for action, position, is_playing in (
                            ("play", 12.5, True),
                            ("seek", 24.0, True),
                            ("pause", 24.0, False),
                        ):
                            sender = host if action == "play" else second_host
                            other_host = second_host if sender is host else host
                            sender.send_text(json.dumps({
                                "type": "playback_update",
                                "action": action,
                                "playback_position_seconds": position,
                            }))
                            synchronized = viewer.receive_json()
                            assert synchronized["type"] == "state_sync"
                            assert synchronized["playback_position_seconds"] == position
                            assert synchronized["is_playing"] is is_playing
                            assert other_host.receive_json() == synchronized

                            db = SessionLocal()
                            try:
                                stored = db.query(RoomState).filter(
                                    RoomState.room_id == room_id
                                ).one()
                                assert stored.playback_position_seconds == position
                                assert stored.is_playing is is_playing
                            finally:
                                db.close()
                        playback_verified = True
        except WebSocketDisconnect:
            assert playback_verified
    finally:
        _cleanup_test_room(room_id, video_id)


def _room_data_for(room_id: str):
    """Return the in-memory room_data dict for a room, or None if absent."""
    from app.routers.ws import _room_data

    return _room_data.get(room_id)


def test_websocket_participant_cleanup_on_registered_disconnect(client, db_session):
    """Registered participant disconnect: nickname + participant removed from _room_data."""
    from app.routers.ws import _connections

    room_id = "ws-cleanup-reg-room"
    video_id = "ws-cleanup-reg-video"
    host_secret = "cleanup-reg-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws:
                _authenticate_host(ws, room_id, host_secret)
                _register_nickname(ws, "Alice")

                # While connected: nickname and participant are registered.
                rd = _room_data_for(room_id)
                assert rd is not None
                assert "alice" in rd["nicknames"]
                assert len(rd["participants"]) == 1
                assert room_id in _connections
                assert len(_connections[room_id]) == 1
        except WebSocketDisconnect:
            pass

        # After disconnect: nickname and participant entries removed.
        rd = _room_data_for(room_id)
        assert rd is not None
        assert "alice" not in rd["nicknames"]
        assert len(rd["participants"]) == 0
        assert room_id not in _connections or len(_connections[room_id]) == 0
    finally:
        _cleanup_test_room(room_id, video_id)


def test_websocket_participant_left_broadcast_to_remaining_client(client, db_session):
    """When one participant disconnects, the remaining client receives participant_left."""
    room_id = "ws-left-bcast-room"
    video_id = "ws-left-bcast-video"
    host_secret = "left-bcast-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        # Client 1: host "Alice"
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws1:
                _authenticate_host(ws1, room_id, host_secret)
                _register_nickname(ws1, "Alice")

                # Client 2: viewer "Bob" (separate context manager nested inside ws1's)
                try:
                    with client.websocket_connect(f"/ws/{room_id}") as ws2:
                        # Viewer: no host secret -> backend allows viewer access.
                        ws2.receive_json()  # state_sync
                        ws2.receive_json()  # chat_history
                        ws2.send_text(json.dumps({}))
                        auth_response = ws2.receive_json()
                        assert auth_response["type"] == "auth_response"
                        assert auth_response["role"] == "viewer"
                        _register_nickname(ws2, "Bob")

                        # Both registered: participants list has Alice + Bob.
                        rd = _room_data_for(room_id)
                        assert len(rd["nicknames"]) == 2
                        assert len(rd["participants"]) == 2

                        # Now disconnect client 1 (exit its context manager).
                        # The outer `with` for ws1 closes when this inner block ends.
                        pass
                except WebSocketDisconnect:
                    pass

                # After ws1's block exited, ws2 should receive participant_left for Alice.
                left_msg = ws2.receive_json()
                assert left_msg["type"] == "participant_left"
                assert left_msg["nickname"] == "Alice"

                # ws2's own registration is intact.
                rd = _room_data_for(room_id)
                assert "alice" not in rd["nicknames"]
                assert "bob" in rd["nicknames"]
                assert len(rd["participants"]) == 1
                assert rd["participants"][0]["nickname"] == "Bob"
        except WebSocketDisconnect:
            pass
    finally:
        _cleanup_test_room(room_id, video_id)


def test_websocket_unregistered_disconnect_no_cleanup(client, db_session):
    """Client disconnecting before registering a nickname causes no cleanup or broadcast."""
    from app.routers.ws import _connections

    room_id = "ws-unreg-room"
    video_id = "ws-unreg-video"
    host_secret = "unreg-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        # Keep ws1 (Alice) connected while ws2 connects unregistered and disconnects.
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws1:
                _authenticate_host(ws1, room_id, host_secret)
                _register_nickname(ws1, "Alice")

                # Alice is registered and connected.
                rd = _room_data_for(room_id)
                assert rd is not None
                assert "alice" in rd["nicknames"]
                assert len(rd["participants"]) == 1

                # Second client authenticates but disconnects before sending a nickname.
                try:
                    with client.websocket_connect(f"/ws/{room_id}") as ws2:
                        ws2.receive_json()  # state_sync
                        ws2.receive_json()  # chat_history
                        ws2.send_text(json.dumps({}))
                        ws2.receive_json()  # auth_response
                        # Disconnect now without completing nickname setup.
                except WebSocketDisconnect:
                    pass

                # Alice's registration is untouched; no stray entries for the unregistered socket.
                rd = _room_data_for(room_id)
                assert "alice" in rd["nicknames"]
                assert len(rd["participants"]) == 1
                assert room_id in _connections
                assert len(_connections[room_id]) == 1
        except WebSocketDisconnect:
            pass

        # After ws1 disconnects too, connections are cleared.
        assert room_id not in _connections or len(_connections[room_id]) == 0
    finally:
        _cleanup_test_room(room_id, video_id)


def test_websocket_multi_connection_disconnect_does_not_affect_others(client, db_session):
    """One of multiple connections disconnecting leaves the others intact."""
    from app.routers.ws import _connections

    room_id = "ws-multi-room"
    video_id = "ws-multi-video"
    host_secret = "multi-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        ws_sockets = []
        nicknames = ["Alice", "Bob", "Charlie"]
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws1:
                _authenticate_host(ws1, room_id, host_secret)
                _register_nickname(ws1, "Alice")
                ws_sockets.append(ws1)

                with client.websocket_connect(f"/ws/{room_id}") as ws2:
                    _authenticate_host(ws2, room_id, host_secret)
                    _register_nickname(ws2, "Bob")
                    ws_sockets.append(ws2)

                    with client.websocket_connect(f"/ws/{room_id}") as ws3:
                        _authenticate_host(ws3, room_id, host_secret)
                        _register_nickname(ws3, "Charlie")
                        ws_sockets.append(ws3)

                        rd = _room_data_for(room_id)
                        assert len(rd["nicknames"]) == 3
                        assert len(rd["participants"]) == 3
                        assert len(_connections[room_id]) == 3

                        # Disconnect Bob (middle connection) only.
                        ws2.close()

                        # Alice and Charlie remain; Bob is gone.
                        rd = _room_data_for(room_id)
                        assert "alice" in rd["nicknames"]
                        assert "charlie" in rd["nicknames"]
                        assert "bob" not in rd["nicknames"]
                        assert len(rd["participants"]) == 2
                        assert len(_connections[room_id]) == 2

                        # Alice and Charlie receive participant_left for Bob.
                        left_alice = ws_sockets[0].receive_json()
                        assert left_alice["type"] == "participant_left"
                        assert left_alice["nickname"] == "Bob"

                        left_charlie = ws_sockets[2].receive_json()
                        assert left_charlie["type"] == "participant_left"
                        assert left_charlie["nickname"] == "Bob"
        except WebSocketDisconnect:
            pass
    finally:
        _cleanup_test_room(room_id, video_id)


def test_websocket_reconnect_same_nickname_after_disconnect(client, db_session):
    """A user can reconnect with the same nickname after disconnecting."""
    room_id = "ws-reconnect-room"
    video_id = "ws-reconnect-video"
    host_secret = "reconnect-secret"

    _create_test_room(room_id, video_id, host_secret)
    try:
        # First connection registers "Alice" then disconnects.
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws1:
                _authenticate_host(ws1, room_id, host_secret)
                _register_nickname(ws1, "Alice")
        except WebSocketDisconnect:
            pass

        # Nickname freed after disconnect.
        rd = _room_data_for(room_id)
        assert rd is not None
        assert "alice" not in rd["nicknames"]
        assert len(rd["participants"]) == 0

        # Reconnect with the same nickname -> accepted (not duplicate).
        try:
            with client.websocket_connect(f"/ws/{room_id}") as ws2:
                _authenticate_host(ws2, room_id, host_secret)
                _register_nickname(ws2, "Alice")

                rd = _room_data_for(room_id)
                assert "alice" in rd["nicknames"]
                assert len(rd["participants"]) == 1
        except WebSocketDisconnect:
            pass
    finally:
        _cleanup_test_room(room_id, video_id)


def test_websocket_initial_sync_failure_removes_connection(client, db_session, monkeypatch):
    """A disconnect during initial sends must not leave a stale broadcast target."""
    from starlette.websockets import WebSocket
    from app.routers.ws import _connections

    room_id = "ws-initial-sync-failure-room"
    video_id = "ws-initial-sync-failure-video"
    _create_test_room(room_id, video_id, "initial-sync-failure-secret")
    original_send_json = WebSocket.send_json
    initial_send_failed = False

    async def fail_on_initial_state(self, data, mode="text"):
        nonlocal initial_send_failed
        if data.get("type") == "state_sync":
            initial_send_failed = True
            raise WebSocketDisconnect(code=1006)
        await original_send_json(self, data, mode)

    try:
        monkeypatch.setattr(WebSocket, "send_json", fail_on_initial_state)
        try:
            with client.websocket_connect(f"/ws/{room_id}"):
                pass
        except WebSocketDisconnect:
            pass

        assert initial_send_failed
        assert room_id not in _connections
    finally:
        _connections.pop(room_id, None)
        _cleanup_test_room(room_id, video_id)


def test_broadcast_removes_socket_after_send_failure():
    """A failed socket is pruned while healthy room connections still receive broadcasts."""
    from app.routers.ws import _broadcast_json, _connections

    room_id = "ws-broadcast-failed-send-room"

    class FailedSocket:
        async def send_text(self, _payload):
            raise WebSocketDisconnect(code=1006)

    class HealthySocket:
        def __init__(self):
            self.payloads = []

        async def send_text(self, payload):
            self.payloads.append(payload)

    failed_socket = FailedSocket()
    healthy_socket = HealthySocket()
    _connections[room_id] = {failed_socket, healthy_socket}
    try:
        asyncio.run(_broadcast_json(room_id, {"type": "state_sync"}))

        assert _connections[room_id] == {healthy_socket}
        assert json.loads(healthy_socket.payloads[0]) == {"type": "state_sync"}
    finally:
        _connections.pop(room_id, None)
