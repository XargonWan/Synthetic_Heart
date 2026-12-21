"""Every setting may say how safe it is to change: ``safe``, ``unsafe`` or nothing (not classified).
It is for the day the synth can edit its own variables; nothing decides on it yet."""

from __future__ import annotations

from typing import Any

import pytest

from core.config_manager import SAFETY_LEVELS, ConfigRegistry, normalize_safety
from core.extensions.manifest import ManifestError, parse_manifest


def manifest(**field: Any) -> dict[str, Any]:
    return {
        "schema": 1,
        "extension": {"id": "dev/x", "name": "X", "description": "x", "author": "me"},
        "changelog": [{"version": "0.1.0", "date": "2026-12-06", "notes": ["first"]}],
        "compat": {"core_api": ">=0.1,<1"},
        "entry": {"module": "m", "function": "main"},
        "config": {"SETTING": {"type": "string", **field}},
    }


@pytest.mark.parametrize("level", ["safe", "unsafe"])
def test_a_manifest_setting_can_declare_its_safety(level: str) -> None:
    assert parse_manifest(manifest(safety=level)).config[0].safety == level


def test_a_setting_nobody_classified_has_no_level() -> None:
    assert parse_manifest(manifest()).config[0].safety == ""


@pytest.mark.parametrize("level", ["dangerous", "Safe ", "yes", 3])
def test_any_other_level_is_refused(level: Any) -> None:
    with pytest.raises(ManifestError) as caught:
        parse_manifest(manifest(safety=level))
    assert "safety" in str(caught.value)


def test_levels_are_normalised() -> None:
    assert SAFETY_LEVELS == ("safe", "unsafe")
    assert normalize_safety(" UNSAFE ") == "unsafe"
    assert normalize_safety("safe") == "safe"
    assert normalize_safety("whatever") == "" and normalize_safety(None) == ""


def registered(**kwargs: Any) -> Any:
    registry = ConfigRegistry()
    registry.get_value("K", "", component="t", **kwargs)
    return registry


def test_the_registry_keeps_and_exports_the_level() -> None:
    registry = registered(safety="safe")
    assert registry._definitions["K"].safety == "safe"  # noqa: SLF001
    exported = {e["key"]: e for e in registry.export_definitions()}
    assert exported["K"]["safety"] == "safe"


def test_a_setting_registered_without_a_level_has_none() -> None:
    assert registered()._definitions["K"].safety == ""  # noqa: SLF001


def test_unsafe_always_wins_when_a_key_is_registered_twice() -> None:
    registry = registered(safety="safe")
    registry.get_value("K", "", component="t", safety="unsafe")
    assert registry._definitions["K"].safety == "unsafe"  # noqa: SLF001
    registry.get_value("K", "", component="t", safety="safe")
    assert registry._definitions["K"].safety == "unsafe"  # noqa: SLF001
    plain = registered()
    plain.get_value("K", "", component="t", safety="safe")
    assert plain._definitions["K"].safety == "safe"  # noqa: SLF001
