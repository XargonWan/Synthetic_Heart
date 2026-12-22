"""``legacy.read``: an extension reads the old settings it declared, once, from a snapshot."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.legacy_dump import (
    CAP_LEGACY,
    DUMP_NAME,
    ensure_legacy_dump,
    register_legacy_api,
    select,
)
from core.extensions.manifest import Manifest, Permissions, parse_manifest_text
from core.extensions.memory_ports import memory_ports
from tests.test_extensions_gateway import Env
from tests.test_extensions_runtime import h  # noqa: F401  (fixture)


async def config() -> dict[str, str]:
    return {"HASS_TOKEN": "t", "HASS_BASE_URL": "http://ha", "OTHER_KEY": "x"}


async def env_file() -> dict[str, str]:
    return {"HASS_TOKEN": "from-env", "GEMINI_API_KEY": "secret"}


async def nothing() -> dict[str, str]:
    return {}


def manifest(prefixes: tuple[str, ...]) -> Manifest:
    return Manifest(
        id="dev/ha",
        name="ha",
        version="1.0.0",
        core_api=">=0.1",
        permissions=Permissions(capabilities=(CAP_LEGACY,), legacy=prefixes),
    )


@pytest.mark.asyncio
async def test_the_snapshot_is_written_once_and_private(tmp_path: Path) -> None:
    assert await ensure_legacy_dump(tmp_path, config, env_file) is True
    path = tmp_path / DUMP_NAME
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    first = path.read_text()

    async def changed() -> dict[str, str]:
        return {"NEW": "1"}

    assert await ensure_legacy_dump(tmp_path, changed, nothing) is False
    assert path.read_text() == first
    assert json.loads(first)["config"]["HASS_TOKEN"] == "t"


@pytest.mark.asyncio
async def test_a_later_start_writes_it_when_it_was_missing(tmp_path: Path) -> None:
    assert await ensure_legacy_dump(tmp_path, nothing, nothing) is False
    assert not (tmp_path / DUMP_NAME).exists()
    assert await ensure_legacy_dump(tmp_path, config, nothing) is True


@pytest.mark.asyncio
async def test_a_failing_read_never_raises(tmp_path: Path) -> None:
    async def boom() -> dict[str, str]:
        raise RuntimeError("db down")

    assert await ensure_legacy_dump(tmp_path, boom, nothing) is False
    assert not (tmp_path / DUMP_NAME).exists()


def test_select_returns_only_the_prefixes() -> None:
    snap = {"config": {"HASS_A": "1", "X": "2"}, "env": {"HASS_B": "3", "Y": "4"}}
    assert select(snap, ("HASS_",)) == {
        "config": {"HASS_A": "1"},
        "env": {"HASS_B": "3"},
    }
    assert select(snap, ()) == {"config": {}, "env": {}}


@pytest_asyncio.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    grants = MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_legacy_api(gateway, tmp_path)
    e = Env(gateway, grants, memory_ports())
    try:
        yield e
    finally:
        await e.close()


@pytest.mark.asyncio
async def test_the_extension_gets_only_its_prefixes(env: Env, tmp_path: Path) -> None:
    await ensure_legacy_dump(tmp_path, config, env_file)
    client = await env.connect(manifest(("HASS_",)), grant=(CAP_LEGACY,))
    assert await client.call("legacy.read") == {
        "available": True,
        "config": {"HASS_TOKEN": "t", "HASS_BASE_URL": "http://ha"},
        "env": {"HASS_TOKEN": "from-env"},
    }


@pytest.mark.asyncio
async def test_without_a_snapshot_it_says_so(env: Env) -> None:
    client = await env.connect(manifest(("HASS_",)), grant=(CAP_LEGACY,))
    assert (await client.call("legacy.read"))["available"] is False


@pytest.mark.asyncio
async def test_not_granted_is_refused(env: Env, tmp_path: Path) -> None:
    from synth_sdk.rpc import ErrorCode

    await ensure_legacy_dump(tmp_path, config, env_file)
    client = await env.connect(manifest(("HASS_",)), grant=())
    await client.expect(ErrorCode.PERMISSION_DENIED, "legacy.read")


def _toml(permissions: str) -> str:
    return (
        '[extension]\nid = "dev/x"\nname = "x"\nversion = "1.0.0"\n'
        '[compat]\ncore_api = ">=0.1"\n[entry]\nmodule = "ext_main"\nfunction = "main"\n'
        + permissions
    )


def test_the_manifest_ties_the_capability_to_the_prefixes() -> None:
    ok = parse_manifest_text(
        _toml('[permissions]\ncapabilities = ["legacy.read"]\nlegacy = ["HASS_"]\n')
    )
    assert ok.permissions.legacy == ("HASS_",)
    for bad in (
        '[permissions]\ncapabilities = ["legacy.read"]\n',
        '[permissions]\nlegacy = ["HASS_"]\n',
        '[permissions]\ncapabilities = ["legacy.read"]\nlegacy = ["H"]\n',
    ):
        with pytest.raises(Exception):
            parse_manifest_text(_toml(bad))
