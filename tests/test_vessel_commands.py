"""Tests for the /vessel slash command (no DB, no LLM)."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("BOTFATHER_TOKEN", "test")

from core.command_registry import execute_command, list_commands


def test_commands_registered() -> None:
    cmds = list_commands()
    assert "vessel" in cmds
    assert "minecraft" not in cmds  # a world has no command of the Core: it is an extension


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
    out = await execute_command("vessel")
    assert "Rift Vessel" in out
    assert "disabled" in out
    assert "minecraft" in out


@pytest.mark.asyncio
async def test_vessel_bad_subcommand() -> None:
    out = await execute_command("vessel", "explode")
    assert "Use:" in out
