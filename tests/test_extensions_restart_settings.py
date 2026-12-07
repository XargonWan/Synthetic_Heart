"""A setting the manifest marks ``restart = true`` restarts the extension when it changes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from core.extensions.core_ports import CoreConfig
from core.extensions.manifest import ConfigField, parse_manifest_text
from core.extensions.memory_ports import memory_ports
from core.extensions.runtime import ExtensionRuntime

MANIFEST = """
schema = 1
[extension]
id = "dev/x"
name = "X"
version = "1.0.0"
author = "me"
[entry]
module = "ext_main"
[compat]
core_api = ">=0.1"
[config.TOKEN]
type = "string"
restart = true
[config.LABEL]
type = "string"
"""


class TestManifest:
    def test_restart_is_read_and_defaults_to_off(self) -> None:
        manifest = parse_manifest_text(MANIFEST)
        flags = {field.key: field.restart for field in manifest.config}
        assert flags == {"TOKEN": True, "LABEL": False}

    def test_it_must_be_a_boolean(self) -> None:
        from core.extensions.manifest import ManifestError

        with pytest.raises(ManifestError):
            parse_manifest_text(MANIFEST.replace("restart = true", 'restart = "yes"'))


class TestRegistry:
    def test_the_flag_reaches_the_variable_the_page_edits(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from core.config_manager import config_registry

        seen: dict[str, Any] = {}

        def fake_get_value(key: str, default: Any, **kwargs: Any) -> Any:
            seen[key] = kwargs
            return ""

        monkeypatch.setattr(config_registry, "get_value", fake_get_value)
        CoreConfig().get("dev/x", ConfigField(key="TOKEN", restart=True))
        CoreConfig().get("dev/x", ConfigField(key="LABEL"))
        assert seen["EXT__DEV_SX__TOKEN"]["needs_component_reload"] is True
        assert seen["EXT__DEV_SX__LABEL"]["needs_component_reload"] is False
        assert seen["EXT__DEV_SX__TOKEN"]["component"] == "ext:dev/x"


class TestRuntime:
    def _runtime(
        self, tmp_path: Path, handlers: dict[str, Any], delay: float = 0.05
    ) -> ExtensionRuntime:
        return ExtensionRuntime(
            tmp_path,
            memory_ports(),
            restart_binder=lambda component, handler: handlers.__setitem__(
                component, handler
            ),
            restart_delay=delay,
        )

    @pytest.mark.asyncio
    async def test_only_an_extension_with_a_restart_setting_is_bound(
        self, tmp_path: Path
    ) -> None:
        handlers: dict[str, Any] = {}
        runtime = self._runtime(tmp_path, handlers)
        runtime._bind_restart(parse_manifest_text(MANIFEST))  # noqa: SLF001
        runtime._bind_restart(  # noqa: SLF001
            parse_manifest_text(
                MANIFEST.replace("restart = true", "").replace("dev/x", "dev/y")
            )
        )
        assert list(handlers) == ["ext:dev/x"]

    @pytest.mark.asyncio
    async def test_settings_saved_one_after_the_other_restart_it_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        handlers: dict[str, Any] = {}
        runtime = self._runtime(tmp_path, handlers)
        runtime._bind_restart(parse_manifest_text(MANIFEST))  # noqa: SLF001
        restarted: list[str] = []

        async def activate(extension_id: str) -> str:
            restarted.append(extension_id)
            return "started"

        monkeypatch.setattr(runtime, "activate", activate)
        await handlers["ext:dev/x"]()
        await handlers["ext:dev/x"]()
        await asyncio.sleep(0.3)
        assert restarted == ["dev/x"]

    @pytest.mark.asyncio
    async def test_stopping_the_runtime_cancels_a_pending_restart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        handlers: dict[str, Any] = {}
        runtime = self._runtime(tmp_path, handlers, delay=5)
        runtime._bind_restart(parse_manifest_text(MANIFEST))  # noqa: SLF001
        restarted: list[str] = []

        async def activate(extension_id: str) -> str:
            restarted.append(extension_id)
            return "started"

        monkeypatch.setattr(runtime, "activate", activate)
        await handlers["ext:dev/x"]()
        await runtime.stop()
        await asyncio.sleep(0.1)
        assert restarted == []
