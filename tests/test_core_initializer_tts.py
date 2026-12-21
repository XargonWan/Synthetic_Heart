#!/usr/bin/env python3
"""Tests for CoreInitializer behavior regarding plugin-enabled flag."""

import asyncio


def test_disabled_plugin_actions_not_registered():
    from core.core_initializer import core_initializer, PLUGIN_REGISTRY

    # Backup original registry
    original_registry = dict(PLUGIN_REGISTRY)

    class FakePlugin:
        display_name = "Fake TTS"

        def __init__(self):
            self.enabled = False

        def get_supported_actions(self):
            return {"fake_tts_speak": {"description": "fake tts"}}

    try:
        PLUGIN_REGISTRY["fake_tts"] = FakePlugin()

        # Build actions block
        asyncio.run(core_initializer._build_actions_block())

        available = core_initializer.actions_block.get("available_actions", {})
        assert "fake_tts_speak" not in available

    finally:
        # Restore registry
        PLUGIN_REGISTRY.clear()
        PLUGIN_REGISTRY.update(original_registry)
        # Rebuild actions block to previous state
        try:
            asyncio.run(core_initializer._build_actions_block())
        except Exception:
            pass


def test_is_enabled_false_plugin_actions_not_registered() -> None:
    from core.core_initializer import PLUGIN_REGISTRY, core_initializer

    original_registry = dict(PLUGIN_REGISTRY)

    class FakePlugin:
        display_name = "Fake Vision"

        def is_enabled(self) -> bool:
            return False

        def get_supported_actions(self):
            return {"fake_vision": {"description": "fake vision"}}

    try:
        PLUGIN_REGISTRY["fake_vision"] = FakePlugin()

        asyncio.run(core_initializer._build_actions_block())

        available = core_initializer.actions_block.get("available_actions", {})
        assert "fake_vision" not in available

    finally:
        PLUGIN_REGISTRY.clear()
        PLUGIN_REGISTRY.update(original_registry)
        try:
            asyncio.run(core_initializer._build_actions_block())
        except Exception:
            pass


def test_is_enabled_true_plugin_actions_registered() -> None:
    from core.core_initializer import PLUGIN_REGISTRY, core_initializer

    original_registry = dict(PLUGIN_REGISTRY)

    class FakePlugin:
        display_name = "Fake Vision"

        def is_enabled(self) -> bool:
            return True

        def get_supported_actions(self):
            return {"fake_vision": {"description": "fake vision"}}

    try:
        PLUGIN_REGISTRY["fake_vision"] = FakePlugin()

        asyncio.run(core_initializer._build_actions_block())

        available = core_initializer.actions_block.get("available_actions", {})
        assert "fake_vision" in available

    finally:
        PLUGIN_REGISTRY.clear()
        PLUGIN_REGISTRY.update(original_registry)
        try:
            asyncio.run(core_initializer._build_actions_block())
        except Exception:
            pass


def test_real_plugin_actions_follow_runtime_enablement(monkeypatch) -> None:
    from core.config_manager import config_registry
    from core.core_initializer import PLUGIN_REGISTRY, core_initializer
    from plugins.auris_plugin import AurisPlugin
    from plugins.iris_plugin import IrisPlugin
    from plugins.soul_plugin import SoulPlugin
    from plugins.vox_plugin import VoxPlugin

    original_registry = dict(PLUGIN_REGISTRY)
    overrides = {
        "ACTIVE_VOX_ENGINE": "disabled",
        "ACTIVE_AURIS_ENGINE": "disabled",
        "ACTIVE_IRIS_ENGINE": "disabled",
    }

    def fake_get_value(key, default=None, **kwargs):
        return overrides.get(key, default)

    real_plugins = {
        "vox_plugin": VoxPlugin.__new__(VoxPlugin),
        "auris_plugin": AurisPlugin.__new__(AurisPlugin),
        "iris_plugin": IrisPlugin.__new__(IrisPlugin),
        "soul_plugin": SoulPlugin.__new__(SoulPlugin),
    }

    with monkeypatch.context() as patch_ctx:
        patch_ctx.setattr(config_registry, "get_value", fake_get_value)
        PLUGIN_REGISTRY.clear()
        PLUGIN_REGISTRY.update(real_plugins)

        asyncio.run(core_initializer._build_actions_block())
        available = core_initializer.actions_block.get("available_actions", {})

        assert "tts_speak" not in available
        assert "stt_transcribe" not in available
        assert "vision_describe" not in available

        overrides.update(
            {
                "ACTIVE_VOX_ENGINE": "kitten",
                "ACTIVE_AURIS_ENGINE": "vosk",
                "ACTIVE_IRIS_ENGINE": "zen-llm-engine",
            }
        )

        asyncio.run(core_initializer._build_actions_block())
        available = core_initializer.actions_block.get("available_actions", {})

        assert "tts_speak" in available
        assert "stt_transcribe" in available
        assert "vision_describe" not in available
        assert "soul_force_compile" not in available

    PLUGIN_REGISTRY.clear()
    PLUGIN_REGISTRY.update(original_registry)
    try:
        asyncio.run(core_initializer._build_actions_block())
    except Exception:
        pass


def test_a_plugin_registered_while_the_actions_block_builds_does_not_break_it() -> None:
    """Extensions register their interfaces at the same time, each one rebuilding the block."""
    from core.core_initializer import PLUGIN_REGISTRY, core_initializer

    original_registry = dict(PLUGIN_REGISTRY)

    class Late:
        display_name = "Late"
        enabled = True

        def get_supported_actions(self):
            return {}

    class Slow:
        display_name = "Slow"
        enabled = True

        def get_supported_actions(self):
            return {}

        async def get_static_injection(self):
            await asyncio.sleep(0)
            PLUGIN_REGISTRY["late_plugin"] = Late()  # registered during the iteration
            return {}

    try:
        PLUGIN_REGISTRY["slow_plugin"] = Slow()
        asyncio.run(core_initializer._build_actions_block())  # must not raise
    finally:
        PLUGIN_REGISTRY.clear()
        PLUGIN_REGISTRY.update(original_registry)
        try:
            asyncio.run(core_initializer._build_actions_block())
        except Exception:
            pass
