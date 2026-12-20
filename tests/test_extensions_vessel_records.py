"""``bases.*`` and ``quests.*``: a world's bases and quests are kept by the Rift Vessel for every
connector, one operation per call, in the scope of the connector the extension declared."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio

from core.extensions.api import register_core_api
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.memory_ports import memory_ports
from core.extensions.vessel_records import (
    CAP_BASES,
    CAP_QUESTS,
    CoreRecordStore,
    register_vessel_records_api,
)
from core.extensions.vessels import CAP_VESSEL, attach_vessels, register_vessel_api
from synth_sdk.rpc import ErrorCode, RpcError
from tests.test_extensions_gateway import Client, Env
from tests.test_extensions_vessels import WORLD, FakeHost, manifest

CAPS = (CAP_VESSEL, CAP_BASES, CAP_QUESTS)


class FakeStore:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.unavailable = False
        self.answers: dict[str, Any] = {}

    async def call(self, store: str, operation: str, **fields: Any) -> Any:
        if self.unavailable:
            raise RpcError(ErrorCode.UNAVAILABLE, "the Rift Vessel is switched off")
        self.calls.append((store, operation, fields))
        return self.answers.get(operation, {"status": "ok"})


@pytest_asyncio.fixture
async def rig() -> AsyncIterator[tuple[Env, FakeStore]]:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    host, store = FakeHost(), FakeStore()
    register_vessel_api(gateway, host)
    register_vessel_records_api(gateway, store)
    attach_vessels(gateway, host)
    env = Env(gateway, grants, ports)
    try:
        yield env, store
    finally:
        await env.close()


async def connect(env: Env, grant: tuple[str, ...] = CAPS) -> Client:
    return await env.connect(manifest(WORLD, caps=CAPS), grant=grant)


SCOPE = {"scope": "vessel", "game": "tinyworld", "world": "none"}


@pytest.mark.asyncio
async def test_each_base_call_does_one_thing_in_the_scope_of_the_connector(
    rig: tuple[Env, FakeStore],
) -> None:
    env, store = rig
    client = await connect(env)
    point = {"x": 1.0, "y": 64.0, "z": 2.0}
    await client.call("bases.list", name="tinyworld", limit=5)
    await client.call("bases.nearest", name="tinyworld", position=point)
    await client.call(
        "bases.set",
        name="tinyworld",
        base_name="home",
        anchor=point,
        kind="home",
        note="by the lake",
        world="server-1",
    )
    await client.call("bases.update", name="tinyworld", base_id=3, note="bigger")
    await client.call("bases.abandon", name="tinyworld", base_id=3)
    await client.call("bases.delete", name="tinyworld", base_id=4)
    where = {"scope": "vessel", "game": "tinyworld"}
    assert store.calls == [
        ("bases", "list_bases", {"limit": 5, **where, "world": "none"}),
        ("bases", "get_nearest_base", {"position": point, **where, "world": "none"}),
        (
            "bases",
            "set_base",
            {
                "name": "home",
                "anchor": point,
                "kind": "home",
                "note": "by the lake",
                **where,
                "world": "server-1",
            },
        ),
        ("bases", "update_base", {"base_id": 3, "note": "bigger", **SCOPE}),
        ("bases", "update_base", {"base_id": 3, "status": "abandoned", **SCOPE}),
        ("bases", "delete_base", {"base_id": 4, **SCOPE}),
    ]


@pytest.mark.asyncio
async def test_each_quest_call_does_one_thing_in_the_scope_of_the_connector(
    rig: tuple[Env, FakeStore],
) -> None:
    env, store = rig
    client = await connect(env)
    store.answers["get_active_quest"] = {"quest_id": "q1"}
    quests = [{"quest_id": "q1", "title": "Wood", "order_index": 0, "objectives": []}]
    await client.call("quests.register", name="tinyworld", quests=quests)
    assert await client.call("quests.active", name="tinyworld") == {
        "quest": {"quest_id": "q1"}
    }
    await client.call("quests.list", name="tinyworld", limit=10)
    await client.call("quests.complete", name="tinyworld", quest_id="q1")
    await client.call(
        "quests.record_kill", name="tinyworld", mob_kind="zombie", amount=2
    )
    await client.call(
        "quests.evaluate",
        name="tinyworld",
        inventory_counts={"log": 4},
        dimension="overworld",
        has_base=True,
    )
    assert [(c[1], c[2]) for c in store.calls] == [
        ("register_quests", {"quests": quests, **SCOPE}),
        ("get_active_quest", SCOPE),
        ("list_quests", {"limit": 10, **SCOPE}),
        ("complete_quest", {"quest_id": "q1", **SCOPE}),
        ("record_kill", {"mob_kind": "zombie", "amount": 2, **SCOPE}),
        ("get_active_quest", SCOPE),
        (
            "evaluate_quest_objectives",
            {
                "quest": {"quest_id": "q1"},
                "inventory_counts": {"log": 4},
                "dimension": "overworld",
                "has_base": True,
            },
        ),
    ]


@pytest.mark.asyncio
async def test_only_a_connector_the_extension_declared_has_bases_and_quests(
    rig: tuple[Env, FakeStore],
) -> None:
    env, store = rig
    client = await connect(env)
    for method, extra in (
        ("bases.list", {}),
        ("bases.delete", {"base_id": 1}),
        ("quests.active", {}),
        ("quests.register", {"quests": []}),
    ):
        await client.expect(
            ErrorCode.PERMISSION_DENIED, method, name="minecraft", **extra
        )
    assert store.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("grant", "allowed", "refused"),
    [
        ((CAP_VESSEL, CAP_BASES), "bases.list", "quests.active"),
        ((CAP_VESSEL, CAP_QUESTS), "quests.active", "bases.list"),
    ],
)
async def test_each_family_needs_its_own_grant(
    rig: tuple[Env, FakeStore], grant: tuple[str, ...], allowed: str, refused: str
) -> None:
    env, store = rig
    client = await connect(env, grant=grant)
    await client.call(allowed, name="tinyworld")
    await client.expect(ErrorCode.PERMISSION_DENIED, refused, name="tinyworld")
    assert len(store.calls) == 1


@pytest.mark.asyncio
async def test_a_questline_is_bounded_and_a_switched_off_vessel_is_an_answer(
    rig: tuple[Env, FakeStore],
) -> None:
    env, store = rig
    client = await connect(env)
    await client.expect(
        ErrorCode.INVALID_PARAMS,
        "quests.register",
        name="tinyworld",
        quests=[{"quest_id": str(i)} for i in range(101)],
    )
    store.unavailable = True
    await client.expect(ErrorCode.UNAVAILABLE, "bases.list", name="tinyworld")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        ("bases.update", {"base_id": 0}),
        ("bases.set", {"base_name": "x" * 121}),
        ("quests.record_kill", {"mob_kind": "z", "amount": 0}),
        ("bases.nearest", {}),
    ],
)
async def test_bad_parameters_are_refused(
    rig: tuple[Env, FakeStore], bad: tuple[str, dict[str, Any]]
) -> None:
    env, store = rig
    client = await connect(env)
    await client.expect(ErrorCode.INVALID_PARAMS, bad[0], name="tinyworld", **bad[1])
    assert store.calls == []


def test_the_core_store_only_forwards_the_operations_of_the_two_stores() -> None:
    import asyncio

    with pytest.raises(RpcError) as raised:
        asyncio.run(CoreRecordStore().call("bases", "drop_table"))
    assert raised.value.code == ErrorCode.METHOD_NOT_FOUND
    with pytest.raises(RpcError) as other:
        asyncio.run(CoreRecordStore().call("goals", "list_bases"))
    assert other.value.code == ErrorCode.METHOD_NOT_FOUND


@pytest.mark.asyncio
async def test_the_sdk_bases_and_quests_reach_the_gateway_without_a_world(
    rig: tuple[Env, FakeStore],
) -> None:
    """Same rule as the goals: an absent world is left out, never sent as null."""
    from synth_sdk.runtime import Bases, Quests

    env, store = rig
    client = await connect(env)
    await Bases(client)._ask("bases.list", "tinyworld", None, limit=5)  # type: ignore[arg-type]
    await Quests(client).active("tinyworld")  # type: ignore[arg-type]
    assert [c[0] for c in store.calls] == ["bases", "quests"]
