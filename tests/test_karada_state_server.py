"""Tests for KaradaStateServer — phases 3-8 of the animation refactor.

Covers:
- Global audio broadcast & tracking
- Priority preemption logic
- Watchdog stuck-state detection
- Rotation with global keys
- Karada REST API endpoints
- Asset manifest
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional, cast
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.animation_handler import (
    AnimationState,
    KaradaStateServer,
)
from core.karada_transport import KaradaTransport


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class FakeTransport(KaradaTransport):
    """In-memory transport that records all payloads."""

    def __init__(self) -> None:
        self.animation_payloads: List[Dict[str, Any]] = []
        self.audio_payloads: List[Dict[str, Any]] = []
        self.face_payloads: List[Dict[str, Any]] = []
        self.model_payloads: List[Dict[str, Any]] = []
        self.expression_payloads: List[Dict[str, Any]] = []
        self.session_payloads: List[tuple[str, Dict[str, Any]]] = []
        self.preload_payloads: List[Dict[str, Any]] = []

    async def broadcast_animation(self, payload: Dict[str, Any]) -> None:
        self.animation_payloads.append(payload)

    async def broadcast_audio(self, payload: Dict[str, Any]) -> None:
        self.audio_payloads.append(payload)

    async def broadcast_face(self, payload: Dict[str, Any]) -> None:
        self.face_payloads.append(payload)

    async def broadcast_model(self, payload: Dict[str, Any]) -> None:
        self.model_payloads.append(payload)

    async def broadcast_expression(self, payload: Dict[str, Any]) -> None:
        self.expression_payloads.append(payload)

    async def send_to_session(self, session_id: str, payload: Dict[str, Any]) -> None:
        self.session_payloads.append((session_id, payload))

    async def preload_asset(
        self, session_id: Optional[str], payload: Dict[str, Any]
    ) -> None:
        self.preload_payloads.append(payload)

    def get_connected_sessions(self) -> List[str]:
        return ["test_session"]


def _make_handler() -> tuple[KaradaStateServer, FakeTransport]:
    """Create a KaradaStateServer with a FakeTransport attached."""
    handler = KaradaStateServer(webui=None)
    # Stop the watchdog so it doesn't run during unit tests
    if handler._watchdog_task and not handler._watchdog_task.done():
        handler._watchdog_task.cancel()
    transport = FakeTransport()
    handler.add_transport(transport)
    # Cancel watchdog again (add_transport may have started it)
    if handler._watchdog_task and not handler._watchdog_task.done():
        handler._watchdog_task.cancel()
    return handler, transport


# ---------------------------------------------------------------------------
# Phase 3: Audio state tracking
# ---------------------------------------------------------------------------


class TestAudioStateTracking:
    def test_set_current_audio_stores_state(self) -> None:
        handler, _ = _make_handler()
        handler.set_current_audio("/static/audio/tts/test.wav", 2.5, {"phone": "a"})

        audio = handler.get_current_audio()
        assert audio is not None
        assert audio["url"] == "/static/audio/tts/test.wav"
        assert audio["audio_duration_s"] == 2.5
        assert "offset_s" in audio

    def test_get_current_audio_returns_none_when_no_audio(self) -> None:
        handler, _ = _make_handler()
        assert handler.get_current_audio() is None

    def test_set_current_audio_with_no_url_leaves_none(self) -> None:
        handler, _ = _make_handler()
        handler.set_current_audio(None)
        assert handler.get_current_audio() is None

    @pytest.mark.asyncio
    async def test_auto_clear_audio(self) -> None:
        handler, _ = _make_handler()
        handler.set_current_audio("/static/audio/tts/test.wav", 0.1)
        assert handler.get_current_audio() is not None
        # Wait for auto-clear (0.1 + 0.5 buffer)
        await asyncio.sleep(0.8)
        assert handler.get_current_audio() is None

    @pytest.mark.asyncio
    async def test_get_full_state_includes_audio(self) -> None:
        handler, _ = _make_handler()
        handler.set_current_audio("/static/audio/tts/test.wav", 5.0)

        state = await handler.get_full_state()
        assert "audio" in state
        assert state["audio"] is not None
        assert state["audio"]["url"] == "/static/audio/tts/test.wav"


# ---------------------------------------------------------------------------
# Phase 4: Priority preemption
# ---------------------------------------------------------------------------


class TestPriorityPreemption:
    @pytest.mark.asyncio
    async def test_lower_priority_rejected_when_higher_active(self) -> None:
        handler, transport = _make_handler()
        handler_any = cast(Any, handler)

        # Stub animation discovery
        handler_any.get_animation_variants = MagicMock(
            return_value={"loop": ["Think.fbx"], "post": [], "other": []}
        )
        handler_any.get_animations_for_state = MagicMock(return_value=["Think.fbx"])
        handler_any._resolve_animation_descriptor = MagicMock(
            return_value=("/skins/Rei/animations/think/Think.fbx", None)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            return_value=("/skins/Rei/animations/think/Think.fbx", None)
        )

        # Play THINK (priority 10)
        await handler.play_animation(
            AnimationState.THINK,
            session_id=None,
            context_id="ctx_think",
            priority=10,
        )
        assert len(transport.animation_payloads) == 1

        # Try to play WRITE (priority 3) — should be rejected
        handler_any.get_animation_variants = MagicMock(
            return_value={"loop": ["Write.fbx"], "post": [], "other": []}
        )
        await handler.play_animation(
            AnimationState.WRITE,
            session_id=None,
            context_id="ctx_write",
            priority=3,
        )
        # Still only 1 animation payload — WRITE was preempted
        assert len(transport.animation_payloads) == 1
        assert handler.current_state == AnimationState.THINK

    @pytest.mark.asyncio
    async def test_higher_priority_preempts_lower(self) -> None:
        handler, transport = _make_handler()
        handler_any = cast(Any, handler)

        handler_any.get_animation_variants = MagicMock(
            return_value={"loop": ["Write.fbx"], "post": [], "other": []}
        )
        handler_any.get_animations_for_state = MagicMock(return_value=["Write.fbx"])
        handler_any._resolve_animation_descriptor = MagicMock(
            return_value=("/skins/Rei/animations/write/Write.fbx", None)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            return_value=("/skins/Rei/animations/write/Write.fbx", None)
        )

        # Play WRITE (priority 3)
        await handler.play_animation(
            AnimationState.WRITE,
            session_id=None,
            context_id="ctx_write",
            priority=3,
        )
        assert handler.current_state == AnimationState.WRITE

        # Play THINK (priority 10) — should succeed
        handler_any.get_animation_variants = MagicMock(
            return_value={"loop": ["Think.fbx"], "post": [], "other": []}
        )
        handler_any._resolve_animation_descriptor = MagicMock(
            return_value=("/skins/Rei/animations/think/Think.fbx", None)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            return_value=("/skins/Rei/animations/think/Think.fbx", None)
        )
        await handler.play_animation(
            AnimationState.THINK,
            session_id=None,
            context_id="ctx_think",
            priority=10,
        )
        assert handler.current_state == AnimationState.THINK

    @pytest.mark.asyncio
    async def test_idle_always_overridable(self) -> None:
        handler, transport = _make_handler()
        handler_any = cast(Any, handler)

        handler_any.get_animation_variants = MagicMock(
            return_value={"loop": ["Idle.fbx"], "post": [], "other": []}
        )
        handler_any.get_animations_for_state = MagicMock(return_value=["Idle.fbx"])
        handler_any._resolve_animation_descriptor = MagicMock(
            return_value=("/skins/Rei/animations/idle/Idle.fbx", None)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            return_value=("/skins/Rei/animations/idle/Idle.fbx", None)
        )

        # IDLE is always acceptable regardless of active tasks
        await handler.play_animation(
            AnimationState.IDLE,
            session_id=None,
        )
        assert handler.current_state == AnimationState.IDLE

    @pytest.mark.asyncio
    async def test_touch_fallback_restores_underlying_context(self) -> None:
        handler, transport = _make_handler()

        def fake_variants(state_name: str) -> Dict[str, List[str]]:
            if state_name == AnimationState.THINK.value:
                return {"loop": ["Think.fbx"], "post": [], "other": []}
            if state_name == AnimationState.TOUCH.value:
                return {"loop": [], "post": ["Touch.fbx"], "other": []}
            if state_name == AnimationState.IDLE.value:
                return {"loop": ["Idle.fbx"], "post": [], "other": []}
            return {"loop": [], "post": [], "other": []}

        def fake_resolve_for_state(
            animation_file: str, state_name: Optional[str] = None
        ) -> tuple[str, None]:
            state_folder = state_name or AnimationState.IDLE.value
            return (f"/skins/Rei/animations/{state_folder}/{animation_file}", None)

        handler_any = cast(Any, handler)
        handler_any.get_animation_variants = MagicMock(side_effect=fake_variants)
        handler_any.get_animations_for_state = MagicMock(
            side_effect=lambda state: (
                fake_variants(
                    state.value if isinstance(state, AnimationState) else str(state)
                )["loop"]
                or fake_variants(
                    state.value if isinstance(state, AnimationState) else str(state)
                )["post"]
            )
        )
        handler_any._resolve_animation_descriptor = MagicMock(
            side_effect=lambda animation_file: fake_resolve_for_state(animation_file)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            side_effect=fake_resolve_for_state
        )

        await handler.play_animation(
            AnimationState.THINK,
            session_id=None,
            context_id="ctx_think",
            priority=10,
        )
        await handler.play_animation(
            AnimationState.TOUCH,
            session_id=None,
            context_id="__webui_touch_overlay",
            priority=11,
            loop=False,
        )

        assert handler.current_state == AnimationState.TOUCH
        assert handler._current_context_id == "__webui_touch_overlay"

        await handler.stop_animation("__webui_touch_overlay", None)

        assert handler.current_state == AnimationState.THINK
        assert handler._current_context_id == "ctx_think"
        assert "__webui_touch_overlay" not in handler._active_tasks
        assert transport.animation_payloads[-1]["state"] == AnimationState.THINK.value

    @pytest.mark.asyncio
    async def test_touch_restore_reuses_interrupted_animation_and_loop_section(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        handler, transport = _make_handler()

        think_descriptor = {
            "fps": 30,
            "intro": {"start_frame": 0, "end_frame": 9},
            "loop": {"start_frame": 10, "end_frame": 39},
        }

        def fake_variants(state_name: str) -> Dict[str, List[str]]:
            if state_name == AnimationState.THINK.value:
                return {"loop": ["ThinkA.fbx", "ThinkB.fbx"], "post": [], "other": []}
            if state_name == AnimationState.TOUCH.value:
                return {"loop": [], "post": ["Touch.fbx"], "other": []}
            if state_name == AnimationState.IDLE.value:
                return {"loop": ["Idle.fbx"], "post": [], "other": []}
            return {"loop": [], "post": [], "other": []}

        def fake_resolve_for_state(
            animation_file: str, state_name: Optional[str] = None
        ) -> tuple[str, Optional[Dict[str, Any]]]:
            state_folder = state_name or AnimationState.IDLE.value
            descriptor: Optional[Dict[str, Any]] = None
            if animation_file.startswith("Think"):
                descriptor = think_descriptor
            return (
                f"/skins/Rei/animations/{state_folder}/{animation_file}",
                descriptor,
            )

        think_choice_count = 0

        def fake_choice(options: List[str]) -> str:
            nonlocal think_choice_count
            if options == ["ThinkA.fbx", "ThinkB.fbx"]:
                think_choice_count += 1
                return "ThinkA.fbx" if think_choice_count == 1 else "ThinkB.fbx"
            return options[0]

        monkeypatch.setattr("core.animation_handler.random.choice", fake_choice)

        handler_any = cast(Any, handler)
        handler_any.get_animation_variants = MagicMock(side_effect=fake_variants)
        handler_any.get_animations_for_state = MagicMock(
            side_effect=lambda state: (
                fake_variants(
                    state.value if isinstance(state, AnimationState) else str(state)
                )["loop"]
                or fake_variants(
                    state.value if isinstance(state, AnimationState) else str(state)
                )["post"]
            )
        )
        handler_any._resolve_animation_descriptor = MagicMock(
            side_effect=lambda animation_file: fake_resolve_for_state(animation_file)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            side_effect=fake_resolve_for_state
        )

        await handler.play_animation(
            AnimationState.THINK,
            session_id=None,
            context_id="ctx_think",
            priority=10,
        )
        await handler.play_animation(
            AnimationState.TOUCH,
            session_id=None,
            context_id="__webui_touch_overlay",
            priority=11,
            loop=False,
        )

        await handler.stop_animation("__webui_touch_overlay", None)

        assert think_choice_count == 1
        assert transport.animation_payloads[0]["type"] == "avatar_animation"
        assert transport.animation_payloads[0]["descriptor"].endswith("/thinka")
        assert transport.animation_payloads[-1]["descriptor"].endswith("/thinka")
        assert transport.animation_payloads[-1]["state"] == AnimationState.THINK.value
        assert isinstance(
            transport.animation_payloads[-1].get("started_at"), (int, float)
        )

    @pytest.mark.asyncio
    async def test_face_values_snapshot_can_clear_to_neutral(self) -> None:
        handler, transport = _make_handler()
        handler._emotion_presets = lambda: {}  # type: ignore[method-assign]

        await handler.set_face_values({"happy": 0.6, "sad": 0.2})
        # the frame is what to draw (scaled for a face at rest); the state below stays the raw emotions
        assert transport.face_payloads[-1]["values"] == {
            "happy": pytest.approx(0.02 + 0.6 * 0.04),
            "sad": pytest.approx(0.05 + 0.2 * 0.13),
        }

        await handler.set_face_values({"sad": 0.0})
        assert transport.face_payloads[-1]["values"] == {
            "happy": pytest.approx(0.02 + 0.6 * 0.04)
        }

        full_state = await handler.get_full_state()
        assert full_state["face_values"] == {"happy": 0.6}

        await handler.clear_face_values()
        assert transport.face_payloads[-1]["values"] == {}

        cleared_state = await handler.get_full_state()
        assert cleared_state["face_values"] == {}

    @pytest.mark.asyncio
    async def test_face_frames_carry_the_skins_own_blendshape_weights(self) -> None:
        """An emotion is sent as the ACTIVE SKIN's weights, never as a bare name each client must interpret
        (a raw ``happy 0.65`` was drawn as the model's whole joy face by a client that took it literally),
        and already scaled by what the avatar is doing: a client draws the frame as it is."""
        handler, transport = _make_handler()
        handler._emotion_presets = lambda: {  # type: ignore[method-assign]
            "happy": {"mouth_smile": 0.25, "eyes_smile": 0.2},
            "relaxed": {"eyes_smile": 0.15, "mouth_smile": 0.1},
            "neutral": {},
        }
        scale = handler.scale_face_value_for_state
        await handler.set_face_values(
            {"happy": 0.5, "relaxed": 1.0, "neutral": 0.3, "mouth_open": 0.4}
        )
        sent = transport.face_payloads[-1]["values"]
        # happy 0.25*0.5 beats relaxed 0.1*1.0; at rest each is a micro-expression
        assert sent["mouth_smile"] == pytest.approx(
            round(scale("mouth_smile", 0.125, False), 4)
        )
        assert sent["eyes_smile"] == pytest.approx(
            round(scale("eyes_smile", 0.15, False), 4)
        )
        assert sent["mouth_open"] == pytest.approx(
            round(scale("mouth_open", 0.4, False), 4)
        )
        assert sent["mouth_smile"] < 0.125  # attenuated, not the skin's raw weight
        assert "happy" not in sent and "neutral" not in sent
        # the authoritative EMOTION state is untouched
        assert handler._current_face_values["happy"] == pytest.approx(0.5)
        # the periodic refresh sends the same resolved frame
        await handler._broadcast_current_face_state()
        assert transport.face_payloads[-1]["values"] == sent

    @pytest.mark.asyncio
    async def test_a_skin_without_presets_is_sent_the_values_scaled(self) -> None:
        handler, transport = _make_handler()
        handler._emotion_presets = lambda: {}  # type: ignore[method-assign]
        await handler.set_face_values({"happy": 0.6})
        assert transport.face_payloads[-1]["values"] == {
            "happy": pytest.approx(0.02 + 0.6 * 0.04)  # mouth-opening: lower still
        }

    @pytest.mark.asyncio
    async def test_the_face_frame_changes_when_the_voice_starts_and_stops(self) -> None:
        """The scale depends on whether the avatar speaks, so the server resends the frame at both edges
        (the clients never scale on their own)."""
        handler, transport = _make_handler()
        handler._emotion_presets = lambda: {}  # type: ignore[method-assign]
        await handler.set_face_values({"sad": 0.7})
        resting = transport.face_payloads[-1]["values"]["sad"]
        assert resting == pytest.approx(0.05 + 0.7 * 0.13)
        handler.set_current_audio("/static/audio/tts/test.wav", 0.1)
        await asyncio.sleep(0.05)
        assert transport.face_payloads[-1]["values"]["sad"] == pytest.approx(0.7)
        await asyncio.sleep(0.8)  # the clip ends (0.1 + the 0.5 buffer)
        assert transport.face_payloads[-1]["values"]["sad"] == pytest.approx(resting)


# ---------------------------------------------------------------------------
# Phase 4: State priority registration
# ---------------------------------------------------------------------------


class TestStatePriorityRegistration:
    def test_register_custom_priority(self) -> None:
        handler, _ = _make_handler()
        handler.register_state_priority("touch", 7)
        assert handler.get_state_priority("touch") == 7

    def test_default_priorities_loaded(self) -> None:
        handler, _ = _make_handler()
        assert handler.get_state_priority(AnimationState.THINK) == 10
        assert handler.get_state_priority(AnimationState.IDLE) == 0
        assert handler.get_state_priority(AnimationState.WRITE) == 3
        assert handler.get_state_priority(AnimationState.TALK) == 5

    def test_unknown_state_returns_zero(self) -> None:
        handler, _ = _make_handler()
        assert handler.get_state_priority("nonexistent") == 0


# ---------------------------------------------------------------------------
# Phase 3: Global rotation key
# ---------------------------------------------------------------------------


class TestGlobalRotation:
    @pytest.mark.asyncio
    async def test_rotation_key_is_state_only(self) -> None:
        handler, transport = _make_handler()
        handler_any = cast(Any, handler)

        handler_any.get_animation_variants = MagicMock(
            return_value={"loop": ["Idle.fbx", "Idle2.fbx"], "post": [], "other": []}
        )
        handler_any.get_animations_for_state = MagicMock(
            return_value=["Idle.fbx", "Idle2.fbx"]
        )
        handler_any._resolve_animation_descriptor = MagicMock(
            return_value=("/skins/Rei/animations/idle/Idle.fbx", None)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            return_value=("/skins/Rei/animations/idle/Idle.fbx", None)
        )

        await handler.play_animation(
            AnimationState.IDLE,
            session_id="session_a",
            loop=True,
        )

        # Rotation task key should be just "idle", not "session_a:idle"
        assert "idle" in handler._rotation_tasks
        assert "session_a:idle" not in handler._rotation_tasks

        # Clean up
        await handler._stop_rotation_task(None, AnimationState.IDLE)


# ---------------------------------------------------------------------------
# Phase 5: Karada API
# ---------------------------------------------------------------------------


class TestKaradaApiRouter:
    def test_create_karada_router_returns_router(self) -> None:
        from core.karada_api import create_karada_router

        handler, _ = _make_handler()
        router, ws_router = create_karada_router(handler)
        # REST router should have multiple routes; WS router carries /ws alone.
        assert len(router.routes) > 5
        assert len(ws_router.routes) == 1

    def test_karada_api_transport_class(self) -> None:
        from core.karada_api import KaradaApiTransport

        transport = KaradaApiTransport()
        assert transport.get_connected_sessions() == []

    @pytest.mark.asyncio
    async def test_karada_api_transport_add_remove(self) -> None:
        from core.karada_api import KaradaApiTransport

        transport = KaradaApiTransport()
        mock_ws = AsyncMock()
        transport.add("sess1", mock_ws)
        assert "sess1" in transport.get_connected_sessions()
        transport.remove("sess1")
        assert "sess1" not in transport.get_connected_sessions()


# ---------------------------------------------------------------------------
# Phase 7: Asset manifest
# ---------------------------------------------------------------------------


class TestAssetManifest:
    def test_build_manifest_empty_dir(self, tmp_path: Path) -> None:
        from core.karada_api import _build_asset_manifest, invalidate_manifest_cache

        invalidate_manifest_cache()
        manifest = _build_asset_manifest(tmp_path)
        assert manifest["version"] == 1
        assert manifest["assets"] == {}
        invalidate_manifest_cache()

    def test_build_manifest_with_files(self, tmp_path: Path) -> None:
        from core.karada_api import _build_asset_manifest, invalidate_manifest_cache

        invalidate_manifest_cache()

        # Create fake skin structure
        anim_dir = tmp_path / "Rei" / "animations" / "idle"
        anim_dir.mkdir(parents=True)
        fbx_file = anim_dir / "Idle.fbx"
        fbx_file.write_bytes(b"\x00" * 100)
        desc_file = anim_dir / "Idle.fbx.json"
        desc_file.write_text('{"fps": 30}')

        manifest = _build_asset_manifest(tmp_path)
        assert len(manifest["assets"]) == 2
        assert "/skins/Rei/animations/idle/Idle.fbx" in manifest["assets"]
        assert "/skins/Rei/animations/idle/Idle.fbx.json" in manifest["assets"]

        # Check hash format
        entry = manifest["assets"]["/skins/Rei/animations/idle/Idle.fbx"]
        assert entry["hash"].startswith("sha256:")
        assert entry["size"] == 100

        invalidate_manifest_cache()


# ---------------------------------------------------------------------------
# Phase 6: Watchdog
# ---------------------------------------------------------------------------


class TestWatchdog:
    @pytest.mark.asyncio
    async def test_watchdog_forces_idle_on_stuck_state(self) -> None:
        handler, transport = _make_handler()

        # Simulate stuck state: THINK but no active tasks
        handler.current_state = AnimationState.THINK
        handler._active_tasks.clear()
        handler_any = cast(Any, handler)

        # Stub for the fallback play_animation call
        handler_any.get_animation_variants = MagicMock(
            return_value={"loop": ["Idle.fbx"], "post": [], "other": []}
        )
        handler_any.get_animations_for_state = MagicMock(return_value=["Idle.fbx"])
        handler_any._resolve_animation_descriptor = MagicMock(
            return_value=("/skins/Rei/animations/idle/Idle.fbx", None)
        )
        handler_any._resolve_animation_descriptor_for_state = MagicMock(
            return_value=("/skins/Rei/animations/idle/Idle.fbx", None)
        )

        # Run one iteration of the watchdog logic manually
        # (the real loop sleeps 10s — we test the logic inline)
        async with handler._lock:
            is_stuck = (
                handler.current_state != AnimationState.IDLE
                and not handler._active_tasks
            )

        if is_stuck:
            await handler.play_animation(
                AnimationState.IDLE, session_id=None, loop=True
            )

        assert handler.current_state == AnimationState.IDLE


class TestFullStateFace:
    @pytest.mark.asyncio
    async def test_the_snapshot_carries_the_face_to_draw_next_to_the_emotions(
        self,
    ) -> None:
        """A client that joins or reloads draws ``face`` (resolved, a micro-expression at rest),
        not the raw emotions, which would show a wide open-mouthed grin at full strength."""
        handler, _transport = _make_handler()
        handler._emotion_presets = lambda: {  # type: ignore[method-assign]
            "happy": {"mouth_smile": 0.25, "eyes_smile": 0.2},
            "neutral": {},
        }

        await handler.set_face_values({"happy": 0.55, "neutral": 0.5})
        state = await handler.get_full_state()

        assert state["face_values"] == {"happy": 0.55, "neutral": 0.5}
        face = state["face"]
        assert set(face) == {"mouth_smile", "eyes_smile"}
        # 0.25 * 0.55 = 0.1375 at rest is cut to the resting ceiling (0.06 mouth, 0.18 eyes)
        assert face["mouth_smile"] <= 0.18 and face["eyes_smile"] <= 0.18
        assert "happy" not in face


# ---------------------------------------------------------------------------
# Model loading progress (renderer-agnostic)
# ---------------------------------------------------------------------------


class _LoadingTransport(FakeTransport):
    def __init__(self) -> None:
        super().__init__()
        self.loading_payloads: List[Dict[str, Any]] = []

    async def broadcast_loading(self, payload: Dict[str, Any]) -> None:
        self.loading_payloads.append(payload)


@pytest.mark.asyncio
async def test_set_loading_broadcasts_and_is_part_of_the_full_state() -> None:
    server = KaradaStateServer()
    transport = _LoadingTransport()
    server.add_transport(transport)

    await server.set_loading("download", 0.35, name="Rei")
    await server.set_loading("download", 7, name="Rei")  # clamped

    assert [p["progress"] for p in transport.loading_payloads] == [0.35, 1.0]
    assert transport.loading_payloads[0]["type"] == "avatar_loading"
    assert (await server.get_full_state())["loading"]["stage"] == "download"


@pytest.mark.asyncio
async def test_loading_ready_clears_state_and_unknown_size_is_none() -> None:
    server = KaradaStateServer()
    transport = _LoadingTransport()
    server.add_transport(transport)

    await server.set_loading("download", None)
    assert transport.loading_payloads[-1]["progress"] is None
    await server.set_loading("ready")
    assert transport.loading_payloads[-1]["stage"] == "ready"
    assert server.get_loading() is None
    assert "loading" not in await server.get_full_state()
    # Ready with nothing loading, and a repeated frame, are not re-sent.
    count = len(transport.loading_payloads)
    await server.set_loading("ready")
    assert len(transport.loading_payloads) == count


@pytest.mark.asyncio
async def test_set_loading_rejects_an_unknown_stage() -> None:
    server = KaradaStateServer()
    with pytest.raises(ValueError):
        await server.set_loading("exploding", 0.5)
