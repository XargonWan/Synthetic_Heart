"""``chats.send`` and ``chats.turn``: an extension reaches only the chats its operator wrote
into the settings the manifest marks ``chat = true``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from synth_sdk.rpc import ErrorCode

from core.extensions.chats import (
    CAP_CHATS,
    RATE_LIMIT,
    CoreChats,
    register_chats_api,
)
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.manifest import (
    ConfigField,
    Manifest,
    ManifestError,
    Permissions,
    parse_manifest_text,
)
from core.extensions.memory_ports import memory_ports
from tests.test_extensions_gateway import Client, Env
from tests.test_extensions_runtime import h  # noqa: F401  (fixture)


class FakePort:
    """Resolves ``paris``-style bare ids as ``<id>/42`` (the trainer) and records deliveries."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, list[str], bool]] = []
        self.turns: list[tuple[str, str, dict[str, Any], str]] = []
        self.running = {"telegram_bot", "matrix"}
        self.fail = False

    def destination(self, value: str) -> str | None:
        name = value.split("/", 1)[0]
        if name not in self.running:
            return None
        return value if "/" in value else f"{name}/42"

    async def send(
        self, path: str, text: str, media: list[str], voice: bool
    ) -> dict[str, Any]:
        self.sent.append((path, text, media, voice))
        return {"delivered": not self.fail}

    async def turn(
        self, path: str, text: str, context: dict[str, Any], reason: str
    ) -> bool:
        self.turns.append((path, text, context, reason))
        return True


class FakeMedia:
    def __init__(self) -> None:
        self.imported: list[list[dict[str, Any]]] = []

    async def import_inbound(
        self, extension_id: str, items: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        self.imported.append(items)
        return [{"path": f"/core/media/{Path(i['path']).name}"} for i in items]


def manifest(ext: str = "dev/weather") -> Manifest:
    return Manifest(
        id=ext,
        name="weather",
        version="1.0.0",
        core_api=">=0.1",
        permissions=Permissions(capabilities=(CAP_CHATS,)),
        config=(
            ConfigField(key="REPORT_TO", chat=True),
            ConfigField(key="LANGUAGE"),
        ),
    )


class Rig:
    def __init__(
        self, e: Env, port: FakePort, media: FakeMedia, values: dict[str, str]
    ):
        self.e, self.port, self.media, self.values = e, port, media, values


@pytest_asyncio.fixture
async def rig() -> AsyncIterator[Rig]:
    port, media = FakePort(), FakeMedia()
    values: dict[str, str] = {"REPORT_TO": "telegram_bot", "LANGUAGE": "telegram_bot/9"}
    grants = MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_chats_api(
        gateway, port, lambda ext, field: values.get(field.key, ""), lambda: media
    )
    e = Env(gateway, grants, memory_ports())
    try:
        yield Rig(e, port, media, values)
    finally:
        await e.close()


async def connect(r: Rig, ext: str = "dev/weather") -> Client:
    return await r.e.connect(manifest(ext), grant=(CAP_CHATS,))


@pytest.mark.asyncio
async def test_a_bare_interface_id_in_the_setting_means_its_trainer(rig: Rig) -> None:
    client = await connect(rig)
    assert await client.call("chats.send", target="REPORT_TO", text="hi") == {
        "delivered": True
    }
    assert rig.port.sent == [("telegram_bot/42", "hi", [], False)]


@pytest.mark.asyncio
async def test_a_full_path_is_delivered_as_the_operator_wrote_it(rig: Rig) -> None:
    rig.values["REPORT_TO"] = "matrix/!room:server/$thread"
    client = await connect(rig)
    await client.call("chats.send", target="REPORT_TO", text="hi")
    assert rig.port.sent[0][0] == "matrix/!room:server/$thread"


@pytest.mark.asyncio
async def test_only_a_setting_marked_chat_can_be_a_target(rig: Rig) -> None:
    client = await connect(rig)
    # LANGUAGE holds a perfectly good path, but the operator did not mean it as a destination.
    await client.expect(
        ErrorCode.INVALID_PARAMS, "chats.send", target="LANGUAGE", text="x"
    )
    await client.expect(ErrorCode.INVALID_PARAMS, "chats.turn", target="NOPE", text="x")
    assert rig.port.sent == [] and rig.port.turns == []


@pytest.mark.asyncio
async def test_an_empty_or_unreachable_setting_is_a_quiet_no_delivery(rig: Rig) -> None:
    client = await connect(rig)
    rig.values["REPORT_TO"] = ""
    assert await client.call("chats.send", target="REPORT_TO", text="x") == {
        "delivered": False,
        "reason": "no destination is set",
    }
    rig.values["REPORT_TO"] = "gone_interface"  # not running
    assert (await client.call("chats.turn", target="REPORT_TO", text="x"))[
        "queued"
    ] is False
    assert rig.port.sent == [] and rig.port.turns == []


@pytest.mark.asyncio
async def test_files_are_copied_by_the_core_and_the_core_paths_are_sent(
    rig: Rig,
) -> None:
    client = await connect(rig)
    await client.call(
        "chats.send",
        target="REPORT_TO",
        text="the report",
        files=["/data/report.pdf"],
        voice=False,
    )
    assert rig.media.imported[0][0]["path"] == "/data/report.pdf"
    assert rig.port.sent[0][2] == ["/core/media/report.pdf"]  # not the extension's path


@pytest.mark.asyncio
async def test_there_must_be_something_to_send_and_not_too_many_files(rig: Rig) -> None:
    client = await connect(rig)
    await client.expect(ErrorCode.INVALID_PARAMS, "chats.send", target="REPORT_TO")
    await client.expect(
        ErrorCode.INVALID_PARAMS,
        "chats.send",
        target="REPORT_TO",
        files=[f"/d/{n}" for n in range(5)],
    )


@pytest.mark.asyncio
async def test_a_turn_carries_its_context_to_the_core(rig: Rig) -> None:
    client = await connect(rig)
    assert await client.call(
        "chats.turn", target="REPORT_TO", text="say the weather", context={"k": 1}
    ) == {"queued": True}
    assert rig.port.turns == [
        ("telegram_bot/42", "say the weather", {"k": 1}, "dev/weather")
    ]
    await client.expect(
        ErrorCode.QUOTA_EXCEEDED,
        "chats.turn",
        target="REPORT_TO",
        text="x",
        context={"big": "x" * 5000},
    )


@pytest.mark.asyncio
async def test_a_failed_delivery_says_so(rig: Rig) -> None:
    rig.port.fail = True
    client = await connect(rig)
    assert await client.call("chats.send", target="REPORT_TO", text="x") == {
        "delivered": False
    }


@pytest.mark.asyncio
async def test_it_is_rate_limited_per_extension(rig: Rig) -> None:
    client = await connect(rig)
    for _ in range(RATE_LIMIT):
        await client.call("chats.send", target="REPORT_TO", text="x")
    await client.expect(
        ErrorCode.QUOTA_EXCEEDED, "chats.send", target="REPORT_TO", text="x"
    )
    other = await connect(rig, "dev/other")  # its own budget
    assert (await other.call("chats.send", target="REPORT_TO", text="x"))["delivered"]


@pytest.mark.asyncio
async def test_it_needs_the_capability(rig: Rig) -> None:
    client = await rig.e.connect(manifest(), grant=())
    with pytest.raises(Exception):
        await client.call("chats.send", target="REPORT_TO", text="x")
    assert rig.port.sent == []


# -- the manifest ------------------------------------------------------------------------------

BASE = """
schema = 1
[extension]
id = "dev/weather"
name = "Weather"
description = "d"
author = "me"
[[changelog]]
version = "0.1.0"
date = "2026-12-06"
notes = ["first"]
[compat]
core_api = ">=0.1,<1"
[entry]
module = "ext_main"
"""


def test_a_chat_setting_and_the_capability_go_together() -> None:
    both = BASE + (
        '[permissions]\ncapabilities = ["chats.deliver"]\n'
        '[config.REPORT_TO]\ntype = "string"\nchat = true\n'
    )
    assert parse_manifest_text(both).config[0].chat is True
    for text in (
        BASE + '[config.REPORT_TO]\ntype = "string"\nchat = true\n',  # no capability
        BASE + '[permissions]\ncapabilities = ["chats.deliver"]\n',  # no setting
    ):
        with pytest.raises(ManifestError):
            parse_manifest_text(text)


def test_only_a_text_setting_can_name_a_chat() -> None:
    text = BASE + (
        '[permissions]\ncapabilities = ["chats.deliver"]\n'
        '[config.N]\ntype = "int"\nchat = true\n'
    )
    with pytest.raises(ManifestError):
        parse_manifest_text(text)


# -- the Core's own port --------------------------------------------------------------------------


def test_the_core_port_resolves_only_running_interfaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.config
    import core.core_initializer as ci

    monkeypatch.setattr(ci, "INTERFACE_REGISTRY", {"telegram_bot": object()})
    monkeypatch.setattr(
        core.config,
        "get_trainer_id",
        lambda name: 7 if name == "telegram_bot" else None,
    )
    port = CoreChats()
    assert port.destination("telegram_bot") == "telegram_bot/7"
    assert port.destination("telegram_bot/55/3") == "telegram_bot/55/3"
    assert port.destination("matrix") is None  # not running
    monkeypatch.setattr(core.config, "get_trainer_id", lambda name: None)
    assert port.destination("telegram_bot") is None  # no trainer set there


@pytest.mark.asyncio
async def test_the_core_port_sends_through_the_models_own_send_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.action_parser as ap

    seen: list[dict[str, Any]] = []

    async def fake_dispatch(
        action: dict[str, Any], context: dict[str, Any], bot: Any, original: Any
    ) -> dict[str, Any]:
        seen.append(action["payload"])
        return {"ok": True}

    monkeypatch.setattr(ap, "_dispatch_send_message", fake_dispatch)
    port = CoreChats()
    assert await port.send("telegram_bot/7", "hi", ["/m/a.ogg"], True) == {
        "delivered": True
    }
    assert seen == [
        {
            "interface_path": "telegram_bot/7",
            "text": "hi",
            "media": ["/m/a.ogg"],
            "send_as_voice": True,
        }
    ]

    async def refused(*a: Any, **k: Any) -> dict[str, Any]:
        return {"ok": False, "error": "no such chat"}

    monkeypatch.setattr(ap, "_dispatch_send_message", refused)
    assert (await port.send("telegram_bot/7", "hi", [], False))["delivered"] is False


@pytest.mark.asyncio
async def test_the_core_port_queues_a_turn_anchored_to_the_real_recipient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.core_initializer as ci
    from core import message_queue

    iface = object()
    monkeypatch.setattr(ci, "INTERFACE_REGISTRY", {"telegram_bot": iface})
    got: dict[str, Any] = {}
    calls: list[Any] = []

    async def fake(bot: Any, message: Any, **kw: Any) -> None:
        calls.append(bot)
        got.update(kw)
        got["message"] = message

    monkeypatch.setattr(message_queue, "enqueue_low_priority", fake)
    port = CoreChats()
    assert await port.turn("telegram_bot/31321637", "weather?", {"a": 1}, "dev/w")
    assert calls == [iface]
    assert got["interface_id"] == "telegram_bot"
    assert got["priority"] == message_queue.PRIORITY_LOW
    assert got["message"].interface_path == "telegram_bot/31321637"
    assert got["message"].chat_id == 31321637  # not -1: the bulletin reaches the person
    assert "telegram_bot/31321637" in got["message"].text
    memory = got["context_memory"]
    assert memory["allowed_action_types"] == ["send_message"]
    assert memory["extension"] == {"id": "dev/w", "context": {"a": 1}}
    assert not await port.turn("matrix/!x", "weather?", {}, "dev/w")  # not running


@pytest.mark.asyncio
async def test_a_queued_turn_returns_without_running_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The gateway gives chats.turn seconds, a model turn takes minutes: the port only
    # queues, so the call returns at once and the Core's consumer does the rest.
    import core.core_initializer as ci
    from core import message_queue

    monkeypatch.setattr(ci, "INTERFACE_REGISTRY", {"telegram_bot": object()})
    queued: list[Any] = []

    async def fake(bot: Any, message: Any, **kw: Any) -> None:
        queued.append(message)

    monkeypatch.setattr(message_queue, "enqueue_low_priority", fake)
    assert await asyncio.wait_for(
        CoreChats().turn("telegram_bot/7", "w", {}, "dev/w"), 1
    )
    assert len(queued) == 1
