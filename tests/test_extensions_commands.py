"""Slash commands an extension adds: ownership of the names, trainer-only, clean-up."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
import pytest_asyncio
from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.api import register_core_api
from core.extensions.commands import (
    CAP_COMMANDS,
    MAX_COMMANDS,
    register_command_api,
)
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.manifest import Manifest, Permissions
from core.extensions.memory_ports import memory_ports
from tests.test_extensions_gateway import Client, Env


class FakePort:
    """A registry that already holds a Core command (``help``)."""

    def __init__(self) -> None:
        self.handlers: dict[str, Callable[..., Awaitable[str]]] = {}
        self.described: dict[str, tuple[str, str]] = {}
        self.core = {"help"}

    def has(self, name: str) -> bool:
        return name in self.core or name in self.handlers

    def register(
        self,
        name: str,
        handler: Callable[..., Awaitable[str]],
        usage: str,
        description: str,
    ) -> None:
        self.handlers[name] = handler
        self.described[name] = (usage, description)

    def unregister(self, name: str) -> None:
        self.handlers.pop(name, None)
        self.described.pop(name, None)


def manifest(ident: str = "dev/diary") -> Manifest:
    return Manifest(
        id=ident,
        name=ident,
        version="1.0.0",
        core_api=">=0.1",
        permissions=Permissions(capabilities=(CAP_COMMANDS,)),
    )


@pytest_asyncio.fixture
async def rig() -> AsyncIterator[tuple[Env, FakePort, Client]]:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    port = FakePort()
    register_command_api(gateway, port)
    env = Env(gateway, grants, ports)
    client = await env.connect(manifest(), grant=(CAP_COMMANDS,))
    try:
        yield env, port, client
    finally:
        await env.close()


def answer(client: Client, seen: list[dict[str, Any]], reply: Any) -> None:
    original = client.peer._handler  # noqa: SLF001

    async def handler(method: str, params: Any, notification: bool) -> Any:
        if method == "command.run":
            seen.append(dict(params))
            if isinstance(reply, Exception):
                raise reply
            return reply
        return await original(method, params, notification)

    client.peer._handler = handler  # noqa: SLF001


@pytest.mark.asyncio
async def test_a_registered_command_is_announced_and_runs_on_the_extension(
    rig: tuple[Env, FakePort, Client],
) -> None:
    _, port, client = rig
    await client.call(
        "commands.register",
        name="diary",
        usage="/diary [days]",
        description="Read the diary",
    )
    assert port.described["diary"] == ("/diary [days]", "Read the diary")
    seen: list[dict[str, Any]] = []
    answer(client, seen, {"text": "three entries"})
    assert await port.handlers["diary"]("7") == "three entries"
    assert seen == [{"name": "diary", "args": ["7"], "interface_path": ""}]


@pytest.mark.asyncio
async def test_a_plain_string_reply_and_a_failing_extension(
    rig: tuple[Env, FakePort, Client],
) -> None:
    _, port, client = rig
    await client.call("commands.register", name="diary")
    answer(client, [], "hello")
    assert await port.handlers["diary"]() == "hello"
    answer(client, [], RpcError(ErrorCode.INTERNAL_ERROR, "boom"))
    assert "boom" in await port.handlers["diary"]()


@pytest.mark.asyncio
async def test_the_extension_cannot_take_a_core_command(
    rig: tuple[Env, FakePort, Client],
) -> None:
    _, port, client = rig
    with pytest.raises(RpcError) as caught:
        await client.call("commands.register", name="help")
    assert caught.value.code == ErrorCode.INVALID_PARAMS
    assert "help" not in port.handlers


@pytest.mark.asyncio
async def test_another_extension_cannot_take_the_name_either(
    rig: tuple[Env, FakePort, Client],
) -> None:
    env, port, client = rig
    await client.call("commands.register", name="diary")
    other = await env.connect(manifest("dev/other"), grant=(CAP_COMMANDS,))
    with pytest.raises(RpcError):
        await other.call("commands.register", name="diary")
    # The owner can register it again (a restart) and remove it.
    await client.call("commands.register", name="diary", description="again")
    await client.call("commands.unregister", name="diary")
    assert "diary" not in port.handlers
    # Removing somebody else's command does nothing.
    await client.call("commands.register", name="mine")
    await other.call("commands.unregister", name="mine")
    assert "mine" in port.handlers


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Diary", "9lives", "has space", "a" * 33, "../x"])
async def test_a_bad_name_is_refused(
    rig: tuple[Env, FakePort, Client], name: str
) -> None:
    _, _, client = rig
    with pytest.raises(RpcError) as caught:
        await client.call("commands.register", name=name)
    assert caught.value.code == ErrorCode.INVALID_PARAMS


@pytest.mark.asyncio
async def test_an_extension_has_a_limited_number_of_commands(
    rig: tuple[Env, FakePort, Client],
) -> None:
    _, _, client = rig
    for index in range(MAX_COMMANDS):
        await client.call("commands.register", name=f"c{index}")
    with pytest.raises(RpcError):
        await client.call("commands.register", name="one_more")


@pytest.mark.asyncio
async def test_the_commands_go_away_with_the_extension(
    rig: tuple[Env, FakePort, Client],
) -> None:
    env, port, client = rig
    await client.call("commands.register", name="diary")
    await env.close()
    assert port.handlers == {}


@pytest.mark.asyncio
async def test_without_the_grant_nothing_is_registered() -> None:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    port = FakePort()
    register_command_api(gateway, port)
    env = Env(gateway, grants, ports)
    client = await env.connect(manifest(), grant=())
    try:
        with pytest.raises(RpcError) as caught:
            await client.call("commands.register", name="diary")
        assert caught.value.code == ErrorCode.PERMISSION_DENIED
        assert port.handlers == {}
    finally:
        await env.close()


@pytest.mark.asyncio
async def test_the_chat_the_command_was_typed_in_travels_with_it(
    rig: tuple[Env, FakePort, Client],
) -> None:
    from types import SimpleNamespace

    _, port, client = rig
    await client.call("commands.register", name="leave")
    seen: list[dict[str, Any]] = []
    answer(client, seen, "bye")
    handler = port.handlers["leave"]
    await handler("x", interface_context={"interface_path": "discord_bot/1/2"})
    wrapped = SimpleNamespace(interface_path="discord_bot/3/4")
    await handler(interface_context={"bot": None, "wrapped": wrapped})
    await handler(interface_context=None)
    assert [s["interface_path"] for s in seen] == [
        "discord_bot/1/2",
        "discord_bot/3/4",
        "",
    ]


@pytest.mark.asyncio
async def test_the_sdk_hands_the_path_only_to_a_handler_that_asks_for_it() -> None:
    from synth_sdk.runtime import Commands

    class Ctx:
        def handle(self, *_: Any) -> None: ...

    commands = Commands(Ctx())  # type: ignore[arg-type]

    async def plain(*words: str) -> str:
        return "plain " + " ".join(words)

    def aware(*words: str, interface_path: str) -> str:
        return f"{interface_path}|{' '.join(words)}"

    commands._handlers.update({"plain": plain, "aware": aware})  # noqa: SLF001
    params = {"args": ["a"], "interface_path": "x/1"}
    assert await commands._run({"name": "plain", **params}) == {"text": "plain a"}  # noqa: SLF001
    assert await commands._run({"name": "aware", **params}) == {"text": "x/1|a"}  # noqa: SLF001
