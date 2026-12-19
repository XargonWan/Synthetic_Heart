"""Every setting an extension declares is listed on its page; ``advanced`` ones are marked."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.extensions.core_ports import CoreConfig
from core.extensions.manifest import ManifestError, parse_manifest_text
from core.extensions.runtime import ExtensionRuntime
from core.extensions.webui_store import _read_guide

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
[config.POLL_TIMEOUT]
type = "int"
default = 30
advanced = true
"""


class TestManifest:
    def test_advanced_is_read_and_defaults_to_off(self) -> None:
        manifest = parse_manifest_text(MANIFEST)
        assert {f.key: f.advanced for f in manifest.config} == {
            "TOKEN": False,
            "POLL_TIMEOUT": True,
        }

    def test_advanced_must_be_a_boolean(self) -> None:
        with pytest.raises(ManifestError):
            parse_manifest_text(MANIFEST.replace("advanced = true", 'advanced = "yes"'))


class TestListing:
    def test_declare_registers_every_setting_with_its_advanced_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from core.config_manager import config_registry

        seen: dict[str, dict[str, Any]] = {}
        monkeypatch.setattr(
            config_registry,
            "get_value",
            lambda key, default, **kw: seen.setdefault(key, kw) and default,
        )
        manifest = parse_manifest_text(MANIFEST)
        CoreConfig().declare(manifest.id, manifest.config)
        assert set(seen) == {"EXT__DEV_SX__TOKEN", "EXT__DEV_SX__POLL_TIMEOUT"}
        assert seen["EXT__DEV_SX__POLL_TIMEOUT"]["advanced"] is True
        assert seen["EXT__DEV_SX__TOKEN"]["advanced"] is False
        assert seen["EXT__DEV_SX__TOKEN"]["component"] == "ext:dev/x"

    def test_the_runtime_declares_the_settings_of_a_manifest(self) -> None:
        declared: list[tuple[str, list[str]]] = []

        class Port:
            def declare(self, extension_id: str, fields: Any) -> None:
                declared.append((extension_id, [f.key for f in fields]))

        runtime = object.__new__(ExtensionRuntime)
        runtime._config_port = Port()  # type: ignore[attr-defined]
        runtime._warn = lambda message: None  # type: ignore[method-assign]
        runtime._declare_settings(parse_manifest_text(MANIFEST))
        assert [(i, sorted(k)) for i, k in declared] == [
            ("dev/x", ["POLL_TIMEOUT", "TOKEN"])
        ]


class TestGuide:
    def test_the_guide_is_the_extensions_own_guide_md(self, tmp_path: Path) -> None:
        (tmp_path / "guide.md").write_text("# Setup\n\nDo this.", encoding="utf-8")
        assert _read_guide(tmp_path).startswith("# Setup")

    def test_no_guide_is_empty(self, tmp_path: Path) -> None:
        assert _read_guide(tmp_path) == ""
