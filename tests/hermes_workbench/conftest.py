"""Isolated fixtures for the Hermes Workbench tests.

No live SyntH environment, database or broker is used. The only network is a
temporary in-process loopback HTTP server (helpers.FakeBroker) implementing the
frozen ``wb_wire`` contract for ``snapshot`` and ``feedback``.
"""

from __future__ import annotations

import copy
from typing import Any, Callable

import pytest

from helpers import DEFAULT_SETTINGS, TEST_TOKEN, FakeBroker


@pytest.fixture(autouse=True)
def settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Patch config_registry so no live env/DB is consulted, and block DB helpers."""
    from core.config_manager import config_registry

    values = dict(DEFAULT_SETTINGS)

    def fake_get_value(key: str, default: Any = None, *args: Any, **kwargs: Any) -> Any:
        if key in values:
            return values[key]
        return default

    monkeypatch.setattr(config_registry, "get_value", fake_get_value)
    monkeypatch.setattr(config_registry, "add_listener", lambda *a, **k: None)

    # Prove nothing in these tests reaches a live database.
    async def _db_blocked(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("isolated workbench tests must not use a live DB")

    try:
        import core.db as db_mod

        if hasattr(db_mod, "get_conn_ctx"):
            monkeypatch.setattr(db_mod, "get_conn_ctx", _db_blocked)
        if hasattr(db_mod, "execute_query"):
            monkeypatch.setattr(db_mod, "execute_query", _db_blocked)
    except Exception:
        pass
    try:
        import core.prompt_engine as pe

        if hasattr(pe, "get_conn_ctx"):
            monkeypatch.setattr(pe, "get_conn_ctx", _db_blocked)
    except Exception:
        pass
    return values


@pytest.fixture
def trainer_registry():
    from core.interfaces_registry import get_interface_registry

    registry = get_interface_registry()
    saved = copy.deepcopy(registry._trainer_ids)
    registry.replace_trainer_ids({"telegram_bot": 555, "telegram": 555})
    try:
        yield registry
    finally:
        registry.replace_trainer_ids(saved)


@pytest.fixture
def broker(settings: dict[str, Any]):
    server = FakeBroker(TEST_TOKEN)
    settings["HERMES_WORKBENCH_BROKER_TOKEN"] = TEST_TOKEN
    settings["HERMES_WORKBENCH_BROKER_PORT"] = server.port
    try:
        yield server
    finally:
        server.close()


@pytest.fixture
def hw_module(monkeypatch: pytest.MonkeyPatch):
    import plugins.hermes_workbench.hermes_workbench as hw

    # Registering the plugin at construct time would rebuild the action block
    # (which touches other registries); unit tests exercise the instance
    # directly, and registration is asserted through this recorder.
    registered: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        hw, "register_plugin", lambda name, obj: registered.append((name, obj))
    )
    hw._REGISTERED_FOR_TESTS = registered  # type: ignore[attr-defined]
    return hw


@pytest.fixture
def plugin(hw_module, trainer_registry, settings):
    return hw_module.HermesWorkbenchPlugin()


@pytest.fixture
def enable_all(settings: dict[str, Any], broker: FakeBroker) -> Callable[[], None]:
    def _apply() -> None:
        settings["HERMES_WORKBENCH_ENABLED"] = True
        settings["HERMES_WORKBENCH_ADVISORY_ENABLED"] = True
        settings["HERMES_WORKBENCH_REVIEW_ENABLED"] = True
        settings["HERMES_WORKBENCH_OPT_IN_PATHS"] = "telegram_bot/555"

    return _apply
