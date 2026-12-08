"""Tests for the /rift slash command (no DB, no LLM)."""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault("BOTFATHER_TOKEN", "test")

from core.command_registry import (
    described_commands,
    execute_command,
    help_command,
    list_commands,
    unregister_command,
)
from plugins.rift_vessel.vessel_commands import register_rift_command

register_rift_command()  # the Vessel plugin does this when it loads


def test_commands_registered() -> None:
    cmds = list_commands()
    assert "rift" in cmds and "vessel" not in cmds
    assert (
        "minecraft" not in cmds
    )  # a world has no command of the Core: it is an extension


@pytest.mark.asyncio
async def test_vessel_status_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "core.config_manager.config_registry.get_value",
        lambda key, default=None: "disabled",
    )
    monkeypatch.setattr(
        "core.vessel_registry.VESSEL_REGISTRY.get_available_connectors",
        lambda: ["minecraft"],
    )
    monkeypatch.setattr(
        "core.vessel_registry.VESSEL_REGISTRY.get_connector_meta",
        lambda name: {"label": "Minecraft (Mineflayer)"},
    )
    out = await execute_command("rift")
    assert "Rift Vessel" in out
    assert "disabled" in out
    assert "minecraft" in out


@pytest.mark.asyncio
async def test_vessel_bad_subcommand() -> None:
    out = await execute_command("rift", "explode")
    assert "Use:" in out


@pytest.mark.asyncio
async def test_the_vessel_announces_its_command_in_help() -> None:
    assert any(name == "rift" for name, _, _ in described_commands())
    text = await help_command()
    assert "/rift" in text and "join minecraft" in text


@pytest.mark.asyncio
async def test_a_world_that_is_not_there_yet_is_named_with_the_ones_that_are(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Plugin:
        def _enabled_worlds(self) -> list[str]:
            return ["retroxr"]

        async def connect_world(self, **kwargs: Any) -> Any:
            raise AssertionError("an unavailable world must not be connected")

    monkeypatch.setattr(
        "plugins.rift_vessel.vessel_commands._get_vessel_plugin", lambda: Plugin()
    )
    out = await execute_command("rift", "join", "minecraft")
    assert "minecraft" in out and "retroxr" in out


def test_a_command_without_a_description_is_not_in_help() -> None:
    from core.command_registry import register_command

    async def quiet() -> str:
        return ""

    register_command("zz_quiet", quiet)
    try:
        assert all(n != "zz_quiet" for n, _, _ in described_commands())
    finally:
        unregister_command("zz_quiet")
