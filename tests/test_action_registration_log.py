"""``register_action`` warns only on a real clash between two owners of an action."""

from __future__ import annotations

from typing import Any

import pytest

import core.core_initializer as ci


class _Iface:
    pass


class _Other:
    pass


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    seen: dict[str, list[str]] = {"warning": [], "debug": []}
    monkeypatch.setattr(ci, "log_warning", lambda m, *a, **k: seen["warning"].append(m))
    monkeypatch.setattr(ci, "log_debug", lambda m, *a, **k: seen["debug"].append(m))
    monkeypatch.setattr(ci, "ACTION_REGISTRY", {})
    return seen


def _clashes(seen: dict[str, list[str]], level: str) -> list[str]:
    return [m for m in seen[level] if "already registered" in m]


def test_a_delivery_action_declared_by_another_interface_is_not_a_warning(
    logs: dict[str, list[str]],
) -> None:
    ci.register_action("send_message", _Iface())
    ci.register_action("send_message", _Iface())
    ci.register_action("message_synth_webui", _Iface())
    ci.register_action("message_synth_webui", _Iface())
    assert _clashes(logs, "warning") == []
    assert len(_clashes(logs, "debug")) == 2


def test_the_same_handler_registered_twice_says_nothing(
    logs: dict[str, list[str]],
) -> None:
    handler: Any = _Iface()
    ci.register_action("weather_report", handler)
    ci.register_action("weather_report", handler)
    assert _clashes(logs, "warning") == [] and _clashes(logs, "debug") == []


def test_two_owners_of_an_ordinary_action_still_warn(
    logs: dict[str, list[str]],
) -> None:
    ci.register_action("weather_report", _Iface())
    ci.register_action("weather_report", _Other())
    assert len(_clashes(logs, "warning")) == 1
    assert isinstance(ci.ACTION_REGISTRY["weather_report"], _Other)
