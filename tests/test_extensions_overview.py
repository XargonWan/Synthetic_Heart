"""``extensions.list`` and ``stats.snapshot``: what a dashboard extension reads."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio

from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.manifest import (
    InterfaceProvision,
    Manifest,
    Permissions,
    Provides,
)
from core.extensions.memory_ports import memory_ports
from core.extensions.overview import (
    CAP_LIST,
    CAP_STATS,
    narrow,
    provides_of,
    register_overview_api,
)
from tests.test_extensions_gateway import Client, Env
from tests.test_extensions_runtime import h  # noqa: F401  (fixture)

SNAPSHOT: dict[str, Any] = {
    "today": "2026-11-29",
    "days": {
        "2026-11-29": {"ext.official.telegram_bot.sent": 4, "llm.calls": 9},
        "2026-11-28": {"ext.official.telegram_bot.sent": 6},
    },
    "timings": {
        "ext.official.telegram_bot.send": {"count": 3, "p50": 0.2},
        "llm.latency": {"count": 1},
    },
    "gauges": {
        "ext.official.telegram_bot.chats": {"value": 12.0, "age": 1.0},
        "vessel.up": {"value": 1.0, "age": 1.0},
    },
}


def manifest(*caps: str, ext: str = "dev/dash") -> Manifest:
    return Manifest(
        id=ext,
        name="dash",
        version="1.0.0",
        core_api=">=0.1",
        permissions=Permissions(capabilities=caps),
    )


def installed() -> dict[str, Manifest]:
    bot = Manifest(
        id="official/telegram_bot",
        name="Telegram Bot",
        version="0.1.1",
        core_api=">=0.1",
        provides=Provides(
            interfaces=(InterfaceProvision(id="telegram_bot", paths=("chat",)),)
        ),
    )
    quiet = Manifest(
        id="official/quiet", name="Quiet", version="1.0.0", core_api=">=0.1"
    )
    return {bot.id: bot, quiet.id: quiet}


@pytest_asyncio.fixture
async def env() -> AsyncIterator[Env]:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_overview_api(
        gateway,
        lambda: (installed(), {"official/telegram_bot"}, {"official/telegram_bot"}),
        lambda days: SNAPSHOT,
    )
    e = Env(gateway, grants, ports)
    try:
        yield e
    finally:
        await e.close()


async def connect(
    e: Env, *caps: str, grant: tuple[str, ...] | None = None, ext: str = "dev/dash"
) -> Client:
    return await e.connect(
        manifest(*caps, ext=ext), grant=caps if grant is None else grant
    )


@pytest.mark.asyncio
async def test_the_list_says_what_is_installed_on_and_running(env: Env) -> None:
    client = await connect(env, CAP_LIST)
    rows = {r["id"]: r for r in (await client.call("extensions.list"))["extensions"]}
    bot, quiet = rows["official/telegram_bot"], rows["official/quiet"]
    assert bot["running"] is True and bot["enabled"] is True
    assert bot["provides"] == ["interface:telegram_bot"]
    assert bot["stats_prefix"] == "ext.official.telegram_bot."
    assert quiet["running"] is False and quiet["enabled"] is False


@pytest.mark.asyncio
async def test_a_prefix_narrows_the_statistics_to_one_extension(env: Env) -> None:
    client = await connect(env, CAP_STATS)
    got = await client.call(
        "stats.snapshot", prefix="ext.official.telegram_bot.", days=2
    )
    assert got["counters"] == {"ext.official.telegram_bot.sent": 10}
    assert set(got["timings"]) == {"ext.official.telegram_bot.send"}
    assert got["gauges"] == {"ext.official.telegram_bot.chats": 12.0}


@pytest.mark.asyncio
async def test_without_a_prefix_it_is_everything(env: Env) -> None:
    client = await connect(env, CAP_STATS)
    got = await client.call("stats.snapshot")
    assert got["counters"]["llm.calls"] == 9
    assert "vessel.up" in got["gauges"]


@pytest.mark.asyncio
async def test_both_need_the_capability_declared_and_granted(env: Env) -> None:
    undeclared = await connect(env)
    ungranted = await connect(env, CAP_LIST, CAP_STATS, grant=(), ext="dev/other")
    for client in (undeclared, ungranted):
        for method in ("extensions.list", "stats.snapshot"):
            with pytest.raises(Exception):
                await client.call(method)


def test_narrow_counts_only_the_days_asked() -> None:
    assert narrow(SNAPSHOT, "ext.", 1)["counters"] == {
        "ext.official.telegram_bot.sent": 4
    }


def test_provides_is_flat_and_stable() -> None:
    assert provides_of(installed()["official/quiet"]) == []
