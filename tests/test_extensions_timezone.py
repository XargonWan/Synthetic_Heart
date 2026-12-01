"""``timezone.set``: an extension that knows the house tells the Core's clock."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from synth_sdk.rpc import ErrorCode

from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.manifest import Manifest, Permissions
from core.extensions.memory_ports import memory_ports
from core.extensions.timezone import CAP_ZONE, CoreTimezone, register_timezone_api
from tests.test_extensions_gateway import Client, Env
from tests.test_extensions_runtime import h  # noqa: F401  (fixture)


class FakePort:
    def __init__(self) -> None:
        self.zone = ""

    def valid(self, zone: str) -> bool:
        return zone in ("Europe/Rome", "Asia/Tokyo")

    def get(self) -> str:
        return self.zone

    def set(self, zone: str) -> str:
        self.zone = zone
        return zone


def manifest(ext: str = "dev/ha") -> Manifest:
    return Manifest(
        id=ext,
        name="ha",
        version="1.0.0",
        core_api=">=0.1",
        permissions=Permissions(capabilities=(CAP_ZONE,)),
    )


@pytest_asyncio.fixture
async def env() -> AsyncIterator[tuple[Env, FakePort]]:
    port = FakePort()
    grants = MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_timezone_api(gateway, port)
    e = Env(gateway, grants, memory_ports())
    try:
        yield e, port
    finally:
        await e.close()


async def connect(e: Env, ext: str = "dev/ha") -> Client:
    return await e.connect(manifest(ext), grant=(CAP_ZONE,))


@pytest.mark.asyncio
async def test_a_known_zone_moves_the_clock_and_an_empty_one_gives_it_back(
    env: tuple[Env, FakePort],
) -> None:
    e, port = env
    client = await connect(e)
    assert await client.call("timezone.set", zone="Europe/Rome") == {
        "zone": "Europe/Rome"
    }
    assert port.zone == "Europe/Rome"
    assert await client.call("timezone.set", zone="") == {"zone": ""}
    assert port.zone == ""


@pytest.mark.asyncio
async def test_an_unknown_zone_is_refused_and_the_clock_stays(
    env: tuple[Env, FakePort],
) -> None:
    e, port = env
    client = await connect(e)
    await client.call("timezone.set", zone="Asia/Tokyo")
    await client.expect(ErrorCode.INVALID_PARAMS, "timezone.set", zone="Mars/Olympus")
    assert port.zone == "Asia/Tokyo"


@pytest.mark.asyncio
async def test_the_zone_is_given_back_when_the_extension_goes(
    env: tuple[Env, FakePort],
) -> None:
    e, port = env
    client = await connect(e)
    await client.call("timezone.set", zone="Europe/Rome")
    await e.gateway.sessions["dev/ha"].close()
    for _ in range(50):
        if not port.zone:
            break
        await asyncio.sleep(0.02)
    assert port.zone == ""


@pytest.mark.asyncio
async def test_a_zone_another_extension_set_since_is_not_taken_away(
    env: tuple[Env, FakePort],
) -> None:
    e, port = env
    first = await connect(e, "dev/ha")
    await first.call("timezone.set", zone="Europe/Rome")
    second = await connect(e, "dev/other")
    await second.call("timezone.set", zone="Asia/Tokyo")
    await e.gateway.sessions["dev/ha"].close()
    await asyncio.sleep(0.2)
    assert port.zone == "Asia/Tokyo"


@pytest.mark.asyncio
async def test_it_needs_the_capability(env: tuple[Env, FakePort]) -> None:
    e, port = env
    bare = Manifest(id="dev/x", name="x", version="1.0.0", core_api=">=0.1")
    client = await e.connect(bare, grant=())
    with pytest.raises(Exception):
        await client.call("timezone.set", zone="Europe/Rome")
    assert port.zone == ""


def test_the_core_port_knows_real_zones() -> None:
    port: Any = CoreTimezone()
    assert port.valid("Europe/Rome") and not port.valid("Mars/Olympus")
    try:
        assert port.set("Europe/Rome") == "Europe/Rome"
        assert port.get() == "Europe/Rome"
    finally:
        port.set("")
    assert port.get() == ""
