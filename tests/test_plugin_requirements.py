"""A plugin can declare plugins it cannot run without (``register_plugin_requirements``).

The Rift Vessel needs the Goals plugin. Switched-off requirements keep the dependent from
being loaded or switched on until the operator agrees to switch them on too, and a
requirement cannot be switched off while a plugin that needs it is on.
"""

import asyncio
from typing import Any

import pytest

from core import core_initializer as ci
from core.core_initializer import PLUGIN_REGISTRY, core_initializer


class _Plugin:
    display_name = "Fake"

    def get_supported_actions(self) -> dict[str, Any]:
        return {}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """``needy`` needs ``base``; both are known (ghost) components, both are off."""
    monkeypatch.setattr(ci, "_PLUGIN_REQUIREMENTS", {"needy": ("base",)})
    monkeypatch.setattr(
        core_initializer, "components", dict(core_initializer.components)
    )
    monkeypatch.setattr(
        core_initializer, "loaded_plugins", list(core_initializer.loaded_plugins)
    )
    saved = dict(PLUGIN_REGISTRY)
    PLUGIN_REGISTRY.pop("needy", None)
    PLUGIN_REGISTRY.pop("base", None)
    for name in ("needy", "base"):
        core_initializer.track_component(
            name, "plugin", ci.ComponentStatus.SKIPPED, details="off"
        )
        core_initializer.components[name].module_name = f"fake.{name}"

    async def instantiate(module_name: str, short_name: str) -> bool:
        PLUGIN_REGISTRY[short_name] = _Plugin()
        return True

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(core_initializer, "_instantiate_and_register", instantiate)
    monkeypatch.setattr(core_initializer, "_build_actions_block", nothing)
    monkeypatch.setattr(core_initializer, "_record_toggle_event", nothing)
    monkeypatch.setattr(
        core_initializer, "_is_plugin_enabled", lambda name: name in PLUGIN_REGISTRY
    )

    async def set_value(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr("core.config_manager.config_registry.set_value", set_value)
    yield {}
    PLUGIN_REGISTRY.clear()
    PLUGIN_REGISTRY.update(saved)


def test_a_plugin_is_not_switched_on_while_its_requirement_is_off(world: dict) -> None:
    result = asyncio.run(core_initializer.enable_plugin("needy"))

    assert result["ok"] is False
    assert result["error"] == "requires_plugins"
    assert result["requires"] == ["base"]
    assert "needy" not in PLUGIN_REGISTRY and "base" not in PLUGIN_REGISTRY


def test_the_operator_can_switch_both_on(world: dict) -> None:
    result = asyncio.run(
        core_initializer.enable_plugin("needy", with_requirements=True)
    )

    assert result["ok"] is True
    assert "needy" in PLUGIN_REGISTRY and "base" in PLUGIN_REGISTRY


def test_a_requirement_cannot_be_switched_off_while_it_is_needed(world: dict) -> None:
    asyncio.run(core_initializer.enable_plugin("needy", with_requirements=True))

    refused = asyncio.run(core_initializer.disable_plugin("base"))
    assert refused["ok"] is False
    assert refused["error"] == "required_by_plugins"
    assert refused["required_by"] == ["needy"]
    assert "base" in PLUGIN_REGISTRY

    assert asyncio.run(core_initializer.disable_plugin("needy"))["ok"] is True
    assert asyncio.run(core_initializer.disable_plugin("base"))["ok"] is True


def test_a_plugin_without_requirements_is_unaffected(world: dict) -> None:
    result = asyncio.run(core_initializer.enable_plugin("base"))
    assert result["ok"] is True


def test_the_rift_vessel_declares_its_need_for_goals() -> None:
    import plugins.rift_vessel.vessel_plugin  # noqa: F401  (registers the requirement)

    assert ci.required_plugins("vessel_plugin") == ("goals",)
