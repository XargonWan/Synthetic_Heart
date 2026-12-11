"""Tests for the animation handler system.

This module tests the animation handler's ability to manage VRM animations
and coordinate with the WebUI.
"""

import pytest
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock
from core.animation_handler import (
    KaradaStateServer,
    AnimationState,
    get_karada_state_server,
    set_karada_state_server,
)
from core.karada_ws_transport import WebSocketTransport


@pytest.fixture
def mock_webui():
    """Create a mock WebUI interface."""
    webui = MagicMock()
    webui.connections = {}
    return webui


@pytest.fixture
def animation_handler(mock_webui):
    """Create a KaradaStateServer instance with mock WebUI."""
    handler = KaradaStateServer(mock_webui)
    ws_transport = WebSocketTransport(mock_webui.connections)
    handler.add_transport(ws_transport)
    return handler


@pytest.mark.asyncio
async def test_initialization():
    """Test KaradaStateServer initialization."""
    handler = KaradaStateServer()
    assert handler.current_state == AnimationState.IDLE
    assert handler.current_animation is None
    assert len(handler._active_tasks) == 0


@pytest.mark.asyncio
async def test_set_webui(animation_handler, mock_webui):
    """Test setting WebUI reference."""
    new_webui = MagicMock()
    animation_handler.set_webui(new_webui)
    assert animation_handler.webui == new_webui


@pytest.mark.asyncio
async def test_play_animation(animation_handler, mock_webui):
    """Test playing an animation."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    await animation_handler.play_animation(
        AnimationState.THINK,
        session_id=session_id,
        loop=True,
        context_id="test_context",
    )

    assert animation_handler.current_state == AnimationState.THINK
    assert animation_handler.current_animation == "Thinking.fbx"
    assert mock_ws.send_json.called


@pytest.mark.asyncio
async def test_animation_with_multiple_files(animation_handler, mock_webui):
    """Test animation state with multiple file options (random selection)."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    # Play idle animation multiple times to test random selection
    animations_used = set()
    for _ in range(10):
        await animation_handler.play_animation(
            AnimationState.IDLE, session_id=session_id, loop=True
        )
        animations_used.add(animation_handler.current_animation)

    # Should have used at least one of the idle animations
    # (actual animations may vary based on skins available)
    expected_animations = {"Idle.fbx", "Idle2.fbx"}
    assert animations_used.issubset(expected_animations)


@pytest.mark.asyncio
async def test_play_animation_fallback_to_idle_reports_actual_state(
    animation_handler, mock_webui, monkeypatch
):
    """If a requested state has no variants, the broadcasted state must match the
    actual fallback animation folder rather than the original requested state."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    original_get_variants = animation_handler.get_animation_variants

    def fake_get_variants(state_name: str):
        if state_name == AnimationState.SKIN_CHANGE.value:
            return {"loop": [], "post": [], "other": []}
        return original_get_variants(state_name)

    monkeypatch.setattr(animation_handler, "get_animation_variants", fake_get_variants)

    await animation_handler.play_animation(
        AnimationState.SKIN_CHANGE,
        session_id=session_id,
        loop=False,
    )

    assert animation_handler.current_state == AnimationState.IDLE
    assert animation_handler.current_animation in {"Idle.fbx", "Idle2.fbx"}

    sent = [c[0][0] for c in mock_ws.send_json.call_args_list]
    anim_msgs = [m for m in sent if m.get("type") == "avatar_animation"]
    assert anim_msgs
    msg = anim_msgs[-1]
    assert msg["state"] == "idle"
    assert isinstance(msg.get("descriptor"), str)
    assert msg["descriptor"].startswith("rei/idle/")
    assert isinstance(msg.get("started_at"), (int, float))


@pytest.mark.asyncio
async def test_stop_animation_single_context(animation_handler, mock_webui):
    """Test stopping animation returns to Idle when no contexts are active."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    context_id = "test_context"

    # Start animation with context
    await animation_handler.play_animation(
        AnimationState.THINK, session_id=session_id, context_id=context_id
    )

    assert animation_handler.current_state == AnimationState.THINK

    # Stop context
    await animation_handler.stop_animation(context_id, session_id)

    # Should return to Idle
    assert animation_handler.current_state == AnimationState.IDLE


@pytest.mark.asyncio
async def test_stop_animation_multiple_contexts(animation_handler, mock_webui):
    """Test that stopping one context doesn't affect others."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    context1 = "context1"
    context2 = "context2"

    # Start two contexts — WRITE first (priority 3), then THINK (priority 10).
    # THINK has higher priority so it will not be preempted by WRITE.
    await animation_handler.play_animation(
        AnimationState.WRITE, session_id=session_id, context_id=context1
    )

    await animation_handler.play_animation(
        AnimationState.THINK, session_id=session_id, context_id=context2
    )

    # Stop first context
    await animation_handler.stop_animation(context1, session_id)

    # Should NOT return to Idle because context2 is still active
    assert context2 in animation_handler._active_tasks

    # Stop second context
    await animation_handler.stop_animation(context2, session_id)

    # Now should return to Idle
    assert animation_handler.current_state == AnimationState.IDLE


@pytest.mark.asyncio
async def test_stop_current_context_restores_highest_remaining_context(
    animation_handler, mock_webui, monkeypatch
):
    """Stopping the current dominant context should resume the best remaining one."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    def _resolve_without_descriptor(animation_file: str):
        return animation_file, None

    monkeypatch.setattr(
        animation_handler,
        "_resolve_animation_descriptor",
        _resolve_without_descriptor,
    )
    monkeypatch.setattr(
        animation_handler,
        "_resolve_animation_descriptor_for_state",
        lambda animation_file, state_name: _resolve_without_descriptor(animation_file),
    )

    await animation_handler.play_animation(
        AnimationState.WRITE,
        session_id=session_id,
        context_id="context_write",
    )
    await animation_handler.play_animation(
        AnimationState.THINK,
        session_id=session_id,
        context_id="context_think",
    )

    assert animation_handler.current_state == AnimationState.THINK

    await animation_handler.stop_animation("context_think", session_id)

    assert animation_handler.current_state == AnimationState.WRITE
    assert animation_handler._current_context_id == "context_write"

    sent = [call.args[0] for call in mock_ws.send_json.call_args_list if call.args]
    anim_msgs = [
        payload for payload in sent if payload.get("type") == "avatar_animation"
    ]
    assert anim_msgs
    assert anim_msgs[-1]["state"] == "write"
    assert isinstance(anim_msgs[-1].get("descriptor"), str)


@pytest.mark.asyncio
async def test_transition_to(animation_handler, mock_webui):
    """Test transition_to convenience method."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    await animation_handler.transition_to(
        AnimationState.WRITE, session_id=session_id, context_id="test"
    )

    assert animation_handler.current_state == AnimationState.WRITE
    assert mock_ws.send_json.called


@pytest.mark.asyncio
async def test_animation_without_webui():
    """Test KaradaStateServer without WebUI reference."""
    handler = KaradaStateServer()

    # Should not raise exception, just log warning
    await handler.play_animation(AnimationState.THINK, session_id="test", loop=True)

    assert handler.current_state == AnimationState.THINK


@pytest.mark.asyncio
async def test_animation_without_websocket(animation_handler, mock_webui):
    """Test animation when WebSocket is not connected."""
    session_id = "nonexistent_session"

    # Should not raise exception, just log warning
    await animation_handler.play_animation(
        AnimationState.THINK, session_id=session_id, loop=True
    )

    assert animation_handler.current_state == AnimationState.THINK


@pytest.mark.asyncio
async def test_get_current_state(animation_handler, mock_webui):
    """Test getting current animation state."""
    assert animation_handler.get_current_state() == AnimationState.IDLE

    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    await animation_handler.play_animation(AnimationState.THINK, session_id=session_id)

    assert animation_handler.get_current_state() == AnimationState.THINK


@pytest.mark.asyncio
async def test_get_current_animation(animation_handler, mock_webui):
    """Test getting current animation file."""
    assert animation_handler.get_current_animation() is None

    def test_incomplete_intro_outro_warns():
        ah = KaradaStateServer()
        # intro without start_frame, outro without end_frame
        desc = {
            "intro": {"end_frame": 10},
            "loop": {"start_frame": 11, "end_frame": 20},
            "outro": {"start_frame": 21},
        }
        # Should not raise, but return has_intro=False, has_outro=False
        res = ah._analyze_animation_structure(desc, "incomplete.fbx")
        assert res["has_intro"] is False
        assert res["has_outro"] is False

    def test_thinking_descriptor_classified_as_loop():
        from core.animation_handler import KaradaStateServer

        ah = KaradaStateServer()
        # Ensure search paths include the skins/Rei animations directory
        ah.set_animation_search_paths([ah.SKIN_DEFAULT_ANIMATIONS_DIR])
        variants = ah.get_animation_variants("think")
        # Our Thinking.fbx should be discovered and classified as loop variant
        found = any("Thinking.fbx" == a for a in variants.get("loop", []))
        assert found, f"Thinking.fbx not found in loop variants: {variants}"


@pytest.mark.asyncio
async def test_vrm_animation_broadcast_on_play():
    """Ensure that play_animation broadcasts a avatar_animation message to all
    connected WebSocket clients (KaradaStateServer architecture)."""
    handler = KaradaStateServer()

    sent_messages: list[dict[str, Any]] = []

    class FakeWs:
        async def send_json(self, data: dict[str, Any]) -> None:
            sent_messages.append(data)

    class FakeWebUI:
        def __init__(self) -> None:
            self.connections = {"sess-1": FakeWs()}

    fake = FakeWebUI()
    handler.set_webui(cast(Any, fake))
    ws_transport = WebSocketTransport(cast(Any, fake.connections))
    handler.add_transport(ws_transport)

    # Trigger an animation change
    await handler.play_animation(
        AnimationState.THINK, session_id=None, loop=True, context_id="ctx"
    )

    # At least one avatar_animation message must have been sent
    anim_msgs = [m for m in sent_messages if m.get("type") == "avatar_animation"]
    assert anim_msgs, f"Expected avatar_animation message, got: {sent_messages}"
    assert isinstance(anim_msgs[-1].get("descriptor"), str)
    assert isinstance(anim_msgs[-1].get("started_at"), (int, float))


@pytest.mark.asyncio
async def test_global_handler():
    """Test global KaradaStateServer singleton."""
    handler1 = get_karada_state_server()
    handler2 = get_karada_state_server()

    assert handler1 is handler2

    # Test setting global handler
    new_handler = KaradaStateServer()
    set_karada_state_server(new_handler)

    handler3 = get_karada_state_server()
    assert handler3 is new_handler


@pytest.mark.asyncio
async def test_idle_animation_rotation_task_created(animation_handler, mock_webui):
    """Test that a rotation task is created for idle animations with multiple files."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    # Play idle animation (has multiple files)
    await animation_handler.play_animation(
        AnimationState.IDLE, session_id=session_id, loop=True
    )

    # Check that a rotation task was created (global key, not per-session)
    key = "idle"
    assert key in animation_handler._rotation_tasks
    assert animation_handler._rotation_tasks[key] is not None

    # Clean up the task
    await animation_handler._stop_rotation_task(session_id, AnimationState.IDLE)


@pytest.mark.asyncio
async def test_websocket_message_format(animation_handler, mock_webui):
    """Test WebSocket message format for avatar_animation broadcast."""
    session_id = "test_session"
    mock_ws = AsyncMock()
    mock_webui.connections[session_id] = mock_ws

    await animation_handler.play_animation(
        AnimationState.THINK, session_id=session_id, loop=True
    )

    # send_json may be called multiple times (preloads + animation command)
    assert mock_ws.send_json.called, "Expected send_json to be called at least once"

    # Find the avatar_animation command among all calls
    sent = [c[0][0] for c in mock_ws.send_json.call_args_list]
    anim_msgs = [m for m in sent if m.get("type") == "avatar_animation"]
    assert anim_msgs, (
        f"Expected a avatar_animation message, got types: {[m.get('type') for m in sent]}"
    )

    msg = anim_msgs[-1]  # Last avatar_animation is the final play command
    assert msg["state"] == "think"
    assert isinstance(msg.get("descriptor"), str)
    assert msg["descriptor"].endswith("/thinking")
    assert isinstance(msg.get("started_at"), (int, float))


def test_vrm_expression_weights_follow_the_skin_not_a_fixed_emotion_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A renderer without a browser gets the face the clients get: the skin's own presets
    (a 0.65 ``happy`` is a faint smile), the animation's timed expressions, the override."""
    from datetime import datetime, timezone

    server = KaradaStateServer()
    monkeypatch.setattr(
        server,
        "_emotion_presets",
        lambda: {"happy": {"mouth_smile": 0.25, "eyes_smile": 0.2}},
    )
    monkeypatch.setattr(
        server,
        "_persona_blendshape_map",
        lambda: {
            "mouth_smile": "happy",
            "eyes_smile": "happy",
            "eyes_closed": "blink",
        },
    )
    server._current_face_values = {"happy": 0.8}
    # At rest an emotion is a micro-expression (the WebUI never shows it full) ...
    resting = server.get_vrm_expression_weights()
    assert resting == {"happy": pytest.approx(0.05 + 0.2 * 0.13)}
    # ... and while the voice plays it shows as the skin defines it.
    assert server.get_vrm_expression_weights(speaking=True) == {
        "happy": pytest.approx(0.2)
    }

    # A timed expression of the playing clip shows once its frame is reached.
    started = datetime.fromtimestamp(1000.0, tz=timezone.utc)
    server._current_animation_started_at = started
    server._current_animation_descriptor = {
        "fps": 30,
        "expressions": [{"start_frame": 30, "targets": {"eyes_closed": 1.0}}],
    }
    assert "blink" not in server.get_vrm_expression_weights(now=1000.5)
    assert server.get_vrm_expression_weights(now=1001.5)["blink"] == 1.0

    # The transient override wins over what the emotions say.
    server._current_expression = {
        "type": "avatar_expression_set",
        "targets": {"mouth_smile": 0.9},
    }
    assert server.get_vrm_expression_weights(now=1001.5)["happy"] == pytest.approx(0.9)


def test_face_values_are_scaled_like_the_webui_does() -> None:
    scale = KaradaStateServer.scale_face_value_for_state
    assert scale("mouth_smile", 1.0, False) == pytest.approx(
        0.18
    )  # a resting micro-expression
    assert scale("mouth_smile", 0.0, False) == 0.0
    assert scale("happy", 1.0, False) == pytest.approx(
        0.06
    )  # mouth-opening: lower still
    assert scale("happy", 1.0, True) == pytest.approx(0.12)  # and capped while speaking
    assert scale("sad", 0.7, True) == pytest.approx(0.7)  # the others show in full
    assert (
        scale("eyes_closed", 1.0, False) == 1.0
    )  # blinks, gaze and visemes are never scaled
    assert scale("aa", 0.4, False) == pytest.approx(0.4)


def test_the_playing_animation_is_offered_to_a_renderer_without_a_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """File on disk, descriptor and start time: what the clients get in the Karada payload."""
    import core.animation_handler as ah
    from datetime import datetime, timezone

    server = KaradaStateServer()
    assert server.get_animation_for_render() is None  # nothing playing yet

    root = tmp_path / "repo"
    clip = root / "skins" / "Rei" / "animations" / "think" / "Thinking.fbx"
    clip.parent.mkdir(parents=True)
    clip.write_bytes(b"fbx")
    monkeypatch.setattr(ah, "__file__", str(root / "core" / "animation_handler.py"))
    monkeypatch.setattr(
        server,
        "_resolve_animation_descriptor_for_state",
        lambda animation, state: ("/skins/Rei/animations/think/Thinking.fbx", None),
    )
    server._current_animation_file = "Thinking.fbx"
    server._current_animation_started_at = datetime.fromtimestamp(
        1234.0, tz=timezone.utc
    )
    server._current_animation_descriptor = {"fps": 30, "play_once": True}

    playing = server.get_animation_for_render()
    assert playing is not None
    assert playing["path"] == clip
    assert playing["started_at"] == pytest.approx(1234.0)
    assert playing["descriptor"] == {"fps": 30, "play_once": True}


def test_a_skin_without_face_sections_uses_the_reference_skins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A skin that defines no ``emotions`` / ``blendshape_map`` borrows Rei's, entry by entry: a bare
    ``happy`` would otherwise reach the model's own preset (VRoid's whole open-mouth smile)."""
    import sys
    import types

    skins = {
        "Rei": {
            "emotions": {
                "happy": {"mouth_smile": 0.25},
                "sad": {"mouth_frown": 0.25},
            },
            "blendshape_map": {"mouth_smile": "happy", "mouth_frown": "sad"},
        },
        "Mine": {"emotions": {"happy": {"mouth_smile": 0.5}}},
        "Bare": {"name": "Bare"},
    }

    class _Persona:
        def __init__(self, name: str) -> None:
            self.name = name

    class _Manager:
        _current_persona = _Persona("Mine")

        def _load_persona_json(self, name: str) -> dict | None:
            return skins.get(name)

    manager = _Manager()
    fake = types.SimpleNamespace(get_persona_manager=lambda: manager)
    monkeypatch.setitem(sys.modules, "core.persona_manager", fake)
    server = KaradaStateServer()

    mine = server._emotion_presets()
    assert mine["happy"] == {"mouth_smile": 0.5}  # its own wins, entry by entry
    assert mine["sad"] == {"mouth_frown": 0.25}  # the rest is the reference's
    assert server._persona_blendshape_map()["mouth_smile"] == "happy"

    manager._current_persona = _Persona("Bare")
    assert server._emotion_presets()["happy"] == {"mouth_smile": 0.25}

    manager._current_persona = _Persona("Rei")
    assert server._emotion_presets()["happy"] == {"mouth_smile": 0.25}
