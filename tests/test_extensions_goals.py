"""``goals.*``: an extension's connector keeps her aims in the Core's Goals plugin,
one operation per call."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio

from core.extensions.api import register_core_api
from core.extensions.gateway import Gateway
from core.extensions.goals import CAP_GOALS, CoreGoalsPort, register_goals_api
from core.extensions.grants import MemoryGrantStore
from core.extensions.memory_ports import memory_ports
from core.extensions.vessels import CAP_VESSEL, attach_vessels, register_vessel_api
from synth_sdk.rpc import ErrorCode, RpcError
from tests.test_extensions_gateway import Client, Env
from tests.test_extensions_vessels import WORLD, FakeHost, manifest


class FakePort:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, dict[str, Any]]] = []
        self.unavailable = False

    async def call(self, operation: str, game: str, world: str, **fields: Any) -> Any:
        if self.unavailable:
            raise RpcError(ErrorCode.UNAVAILABLE, "the Goals plugin is switched off")
        self.calls.append((operation, game, world, fields))
        return {"status": "ok", "goal": {"description": "look at the machine"}}


@pytest_asyncio.fixture
async def rig() -> AsyncIterator[tuple[Env, FakePort]]:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    host, port = FakeHost(), FakePort()
    register_vessel_api(gateway, host)
    register_goals_api(gateway, port)
    attach_vessels(gateway, host)
    env = Env(gateway, grants, ports)
    try:
        yield env, port
    finally:
        await env.close()


async def connect(env: Env) -> Client:
    return await env.connect(
        manifest(WORLD, caps=(CAP_VESSEL, CAP_GOALS)), grant=(CAP_VESSEL, CAP_GOALS)
    )


@pytest.mark.asyncio
async def test_each_call_does_one_thing_to_the_goals_of_the_connector(
    rig: tuple[Env, FakePort],
) -> None:
    env, port = rig
    client = await connect(env)

    await client.call("goals.active", name="tinyworld")
    await client.call("goals.list", name="tinyworld", limit=3)
    await client.call(
        "goals.add", name="tinyworld", description="tidy up", steps=["a", "b"], note="n"
    )
    await client.call("goals.note", name="tinyworld", note="half way")
    await client.call("goals.complete_step", name="tinyworld")
    await client.call("goals.add_step", name="tinyworld", text="c", position=2)
    await client.call("goals.remove_step", name="tinyworld", index=2)
    await client.call(
        "goals.retarget", name="tinyworld", target_kind="block", target_name="log"
    )
    await client.call("goals.complete", name="tinyworld", note="done")
    await client.call("goals.abandon", name="tinyworld")
    await client.call("goals.set_plan", name="tinyworld", steps=["x", "y"])
    await client.call("goals.set_step", name="tinyworld", index=1)

    assert [(c[0], c[3]) for c in port.calls] == [
        ("get_active_goal", {}),
        ("list_recent_goals", {"limit": 3}),
        ("add_goal", {"description": "tidy up", "steps": ["a", "b"], "note": "n"}),
        ("add_note", {"note": "half way"}),
        ("complete_step", {}),
        ("add_step", {"text": "c", "position": 2}),
        ("remove_step", {"index": 2}),
        ("retarget", {"target_kind": "block", "target_name": "log"}),
        ("complete_goal", {"note": "done"}),
        ("abandon_goal", {}),
        ("set_plan", {"steps": ["x", "y"]}),
        ("set_step", {"index": 1}),
    ]
    assert {(c[1], c[2]) for c in port.calls} == {("tinyworld", "none")}


@pytest.mark.asyncio
async def test_the_answer_is_the_goal_plugins(rig: tuple[Env, FakePort]) -> None:
    env, _ = rig
    client = await connect(env)
    assert await client.call("goals.complete", name="tinyworld") == {
        "status": "ok",
        "goal": {"description": "look at the machine"},
    }


@pytest.mark.asyncio
async def test_a_world_is_a_scope_level_of_the_connectors_own_aims(
    rig: tuple[Env, FakePort],
) -> None:
    env, port = rig
    client = await connect(env)
    await client.call("goals.active", name="tinyworld", world="house")
    assert port.calls[0][:3] == ("get_active_goal", "tinyworld", "house")


@pytest.mark.asyncio
async def test_no_aim_outside_the_extensions_own_connectors(
    rig: tuple[Env, FakePort],
) -> None:
    env, port = rig
    client = await connect(env)
    for method, extra in (
        ("goals.active", {}),
        ("goals.list", {}),
        ("goals.add", {"description": "x"}),
        ("goals.note", {"note": "x"}),
        ("goals.complete", {}),
        ("goals.abandon", {}),
        ("goals.retarget", {}),
        ("goals.add_step", {"text": "x"}),
        ("goals.complete_step", {}),
        ("goals.remove_step", {"index": 0}),
    ):
        await client.expect(
            ErrorCode.PERMISSION_DENIED, method, name="minecraft", **extra
        )
    assert port.calls == []


@pytest.mark.asyncio
async def test_without_the_grant_nothing_is_reachable(
    rig: tuple[Env, FakePort],
) -> None:
    env, _ = rig
    client = await env.connect(manifest(WORLD), grant=(CAP_VESSEL,))
    await client.expect(ErrorCode.PERMISSION_DENIED, "goals.active", name="tinyworld")


@pytest.mark.asyncio
async def test_a_plan_is_a_bounded_list(rig: tuple[Env, FakePort]) -> None:
    env, port = rig
    client = await connect(env)
    await client.expect(
        ErrorCode.INVALID_PARAMS,
        "goals.add",
        name="tinyworld",
        description="x",
        steps=["s"] * 31,
    )
    assert port.calls == []


@pytest.mark.asyncio
async def test_while_the_goals_plugin_is_off_the_call_says_so(
    rig: tuple[Env, FakePort],
) -> None:
    env, port = rig
    client = await connect(env)
    port.unavailable = True
    await client.expect(ErrorCode.UNAVAILABLE, "goals.active", name="tinyworld")


@pytest.mark.asyncio
async def test_the_core_port_files_under_the_vessel_scope_and_only_known_operations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class Store:
        async def add_goal(self, description: str, **kw: Any) -> dict[str, Any]:
            seen["add"] = (description, kw)
            return {"status": "ok"}

        async def clear_all_goals(self, **kw: Any) -> None:  # not offered to extensions
            raise AssertionError("must not be reachable")

    monkeypatch.setattr(CoreGoalsPort, "_store", staticmethod(lambda: Store()))
    port = CoreGoalsPort()
    await port.call("add_goal", "retroxr", "none", description="tidy")
    assert seen["add"] == (
        "tidy",
        {"scope": "vessel", "game": "retroxr", "world": "none"},
    )
    with pytest.raises(RpcError):
        await port.call("clear_all_goals", "retroxr", "none")


@pytest.mark.asyncio
async def test_an_aim_can_say_where_the_body_heads_from_the_start(
    rig: tuple[Env, FakePort],
) -> None:
    env, port = rig
    client = await connect(env)
    await client.call(
        "goals.add",
        name="tinyworld",
        description="mine some iron",
        destination={"x": 3.0, "z": 4.0},
        target_kind="block",
        target_name="iron_ore",
    )
    assert port.calls[-1][0] == "add_goal"
    assert port.calls[-1][3] == {
        "description": "mine some iron",
        "destination": {"x": 3.0, "z": 4.0},
        "target_kind": "block",
        "target_name": "iron_ore",
    }


@pytest.mark.asyncio
async def test_the_sdk_goals_reach_the_gateway_without_a_world(
    rig: tuple[Env, FakePort],
) -> None:
    """The SDK wrapper, through the real gateway: no world means the key is left out
    (``world=None`` used to be refused as "world must be a string" on every call)."""
    from synth_sdk.runtime import Goals

    env, port = rig
    goals = Goals(await connect(env))  # type: ignore[arg-type]
    await goals.active("tinyworld")
    await goals.add("tinyworld", "look at the machine", note="first")
    await goals.complete("tinyworld")
    assert [c[:3] for c in port.calls] == [
        ("get_active_goal", "tinyworld", "none"),
        ("add_goal", "tinyworld", "none"),
        ("complete_goal", "tinyworld", "none"),
    ]
    await goals.active("tinyworld", world="house")
    assert port.calls[-1][2] == "house"
