"""``actions.provide``: an extension gives the model actions, through a plugin that stands for it."""

from __future__ import annotations

import asyncio
from pathlib import Path
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.actions import (
    CAP_ACTIONS,
    RemoteActionPlugin,
    clean_specs,
    plugin_name,
    register_action_api,
)
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.manifest import Manifest, Permissions, Provides
from core.extensions.memory_ports import memory_ports
from tests.test_extensions_gateway import Client, Env
from tests.test_extensions_runtime import h  # noqa: F401  (fixture)

WEATHER = {
    "get_forecast": {
        "description": "The forecast for a city.",
        "fields": {
            "city": {"type": "string", "description": "Where", "example": "Rome"},
            "days": {"type": "integer", "optional": True},
        },
        "notes": ["Only when the person asks."],
        "security_level": "low",
        "external_effects": ["network"],
    },
    "clear_cache": {"description": "Forget what was fetched."},
}


class FakeHost:
    def __init__(self) -> None:
        self.plugins: dict[str, Any] = {}
        self.log: list[str] = []

    async def register(self, name: str, plugin: Any) -> None:
        self.plugins[name] = plugin
        self.log.append(f"register {name}")

    async def unregister(self, name: str, plugin: Any) -> None:
        if self.plugins.get(name) is plugin:
            del self.plugins[name]
        self.log.append(f"unregister {name}")


def manifest(
    *caps: str, actions: tuple[str, ...] = ("get_forecast", "clear_cache")
) -> Manifest:
    return Manifest(
        id="dev/weather",
        name="Weather",
        version="1.0.0",
        core_api=">=0.1",
        permissions=Permissions(capabilities=caps),
        provides=Provides(actions=actions),
    )


@pytest_asyncio.fixture
async def env() -> AsyncIterator[tuple[Env, FakeHost]]:
    ports, grants, host = memory_ports(), MemoryGrantStore(), FakeHost()
    gateway = Gateway(grants=grants)
    register_action_api(gateway, host)
    e = Env(gateway, grants, ports)
    try:
        yield e, host
    finally:
        await e.close()


async def connect(e: Env, *caps: str, **kw: Any) -> Client:
    return await e.connect(manifest(*caps, **kw), grant=caps)


@pytest.mark.asyncio
async def test_the_plugin_is_registered_and_removed_with_the_extension(
    env: tuple[Env, FakeHost],
) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS)
    got = await client.call("actions.provide", actions=WEATHER, display_name="Weather")
    assert got == {"registered": ["clear_cache", "get_forecast"]}
    plugin = host.plugins["dev_weather"]
    assert plugin.display_name == "Weather" and plugin.extension_id == "dev/weather"
    await e.gateway.sessions["dev/weather"].close()
    for _ in range(50):  # the cleanup runs as the session winds down
        if "dev_weather" not in host.plugins:
            break
        await asyncio.sleep(0.02)
    assert "dev_weather" not in host.plugins
    assert host.log == ["register dev_weather", "unregister dev_weather"]


@pytest.mark.asyncio
async def test_providing_nothing_withdraws_the_extension_actions(
    env: tuple[Env, FakeHost],
) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call("actions.provide", actions=WEATHER)
    assert "dev_weather" in host.plugins
    got = await client.call("actions.provide", actions={})
    assert got == {"registered": []}
    assert "dev_weather" not in host.plugins


@pytest.mark.asyncio
async def test_providing_again_replaces_the_plugin(env: tuple[Env, FakeHost]) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call("actions.provide", actions=WEATHER)
    first = host.plugins["dev_weather"]
    await client.call(
        "actions.provide", actions={"clear_cache": WEATHER["clear_cache"]}
    )
    second = host.plugins["dev_weather"]
    assert second is not first and set(second.specs) == {"clear_cache"}
    assert host.log == [
        "register dev_weather",
        "unregister dev_weather",
        "register dev_weather",
    ]


@pytest.mark.asyncio
async def test_an_action_the_manifest_did_not_declare_is_refused(
    env: tuple[Env, FakeHost],
) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS, actions=("clear_cache",))
    err = await client.expect(
        ErrorCode.INVALID_PARAMS, "actions.provide", actions=WEATHER
    )
    assert "get_forecast" in err.message and host.plugins == {}


@pytest.mark.asyncio
async def test_it_needs_the_capability_declared_and_granted(
    env: tuple[Env, FakeHost],
) -> None:
    e, host = env
    undeclared = await connect(e)
    with pytest.raises(Exception):
        await undeclared.call("actions.provide", actions=WEATHER)
    assert host.plugins == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"get_forecast": "text"},
        {"get_forecast": {"fields": {"city": {"type": "image"}}}},
        {"get_forecast": {"fields": {"Bad Name": {"type": "string"}}}},
        {"get_forecast": {"security_level": "none"}},
        {"get_forecast": {"notes": ["a"] * 9}},
        {"get_forecast": {"external_effects": [1]}},
        {"Get-Forecast": {}},
    ],
)
def test_specs_that_are_off_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(RpcError):
        clean_specs(bad, ("get_forecast", "Get-Forecast"))


def test_clean_specs_still_refuses_an_empty_set() -> None:
    with pytest.raises(RpcError):
        clean_specs({}, ("get_forecast",))


def test_a_spec_is_normalised_and_defaults_to_medium_safety() -> None:
    specs = clean_specs(WEATHER, ("get_forecast", "clear_cache"))
    assert specs["clear_cache"]["security_level"] == "medium"
    assert specs["get_forecast"]["security_level"] == "low"
    assert specs["get_forecast"]["fields"]["days"] == {
        "type": "integer",
        "optional": True,
    }


class FakeSession:
    extension_id = "dev/weather"

    def __init__(self, answer: Any = None, error: str = "") -> None:
        self.answer, self.error, self.calls = answer, error, []

    async def call(self, method: str, params: Any = None, *, timeout: float = 0) -> Any:
        self.calls.append((method, params))
        if self.error:
            raise RpcError(ErrorCode.INTERNAL_ERROR, self.error)
        return self.answer


def plugin(session: FakeSession) -> RemoteActionPlugin:
    specs = clean_specs(WEATHER, ("get_forecast", "clear_cache"))
    return RemoteActionPlugin(session, specs, "Weather")  # type: ignore[arg-type]


def test_the_plugin_declares_what_the_core_reads() -> None:
    p = plugin(FakeSession())
    actions = p.get_supported_actions()
    assert actions["get_forecast"]["required_fields"] == ["city"]
    assert actions["get_forecast"]["optional_fields"] == ["days"]
    assert actions["get_forecast"]["security_level"] == "low"
    assert actions["get_forecast"]["external_effects"] == ["network"]
    prompt = p.get_prompt_instructions("get_forecast")
    assert prompt["payload"]["city"]["example"] == "Rome"
    assert prompt["important_notes"] == ["Only when the person asks."]
    assert p.get_prompt_instructions("nope") == {}
    assert p.get_metadata()["extension_id"] == "dev/weather"


def test_payloads_are_validated_against_the_declared_fields() -> None:
    p = plugin(FakeSession())
    assert p.validate_payload("get_forecast", {"city": "Rome"}) == []
    assert p.validate_payload("get_forecast", {}) == ["payload.city is required"]
    assert p.validate_payload("get_forecast", {"city": 3}) == [
        "payload.city must be a string"
    ]
    # a boolean is not an integer
    assert p.validate_payload("get_forecast", {"city": "R", "days": True}) == [
        "payload.days must be a integer"
    ]
    assert p.validate_payload("unknown", {}) == []


@pytest.mark.asyncio
async def test_execute_asks_the_extension_and_returns_its_answer() -> None:
    session = FakeSession({"status": "success", "message": "Sunny", "secret": "x"})
    result = await plugin(session).execute_action(
        {"type": "get_forecast", "payload": {"city": "Rome"}}
    )
    assert result == {"status": "success", "message": "Sunny"}
    assert len(session.calls) == 1
    method, params = session.calls[0]
    assert method == "action.execute"
    assert params["name"] == "get_forecast"
    assert params["payload"] == {"city": "Rome"}
    assert params["turn"]["beat"] is False
    assert params["turn"]["beat_type"] == ""


@pytest.mark.asyncio
async def test_execute_reports_a_failing_extension_and_unknown_actions() -> None:
    failing = plugin(FakeSession(error="boom"))
    out = await failing.execute_action({"type": "get_forecast", "payload": {}})
    assert out["status"] == "failed" and "boom" in out["message"]
    silent = plugin(FakeSession("not a mapping"))
    assert (await silent.execute_action({"type": "clear_cache"}))["status"] == "failed"
    unknown = plugin(FakeSession())
    out = await unknown.execute_action({"type": "elsewhere"})
    assert out["status"] == "failed" and unknown._session.calls == []  # type: ignore[attr-defined]


def test_the_plugin_name_is_the_id_without_the_slash() -> None:
    assert plugin_name("official/weather_x") == "official_weather_x"
    assert SimpleNamespace  # keep the import used


@pytest.mark.asyncio
async def test_the_core_host_puts_the_plugin_in_the_registries_and_takes_it_out() -> (
    None
):
    from core.core_initializer import ACTION_REGISTRY, PLUGIN_REGISTRY
    from core.extensions.core_interfaces import CoreActionHost

    host = CoreActionHost()
    p = plugin(FakeSession())
    await host.register("dev_weather_test", p)
    try:
        assert PLUGIN_REGISTRY["dev_weather_test"] is p
        handlers = ACTION_REGISTRY["get_forecast"]
        assert p in (handlers if isinstance(handlers, list) else [handlers])
    finally:
        await host.unregister("dev_weather_test", p)
    assert "dev_weather_test" not in PLUGIN_REGISTRY
    assert "get_forecast" not in ACTION_REGISTRY
    await host.unregister("dev_weather_test", p)  # twice is harmless


# ----------------------------------------------------------------- actions.inject


@pytest.fixture(autouse=True)
def _clean_blocks():  # noqa: ANN202
    from core import context_blocks

    yield
    for key in list(context_blocks.keys()):
        context_blocks.unregister(key)


@pytest.mark.asyncio
async def test_a_block_reaches_the_plugin_and_the_prompt_engine(
    env: tuple[Env, FakeHost],
) -> None:
    from core import context_blocks
    from core.prompt_engine import _extension_blocks, _unrendered_injection_keys

    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call("actions.provide", actions=WEATHER)
    got = await client.call(
        "actions.inject",
        blocks={"now": {"heading": "Weather", "text": "Sunny, 21 C"}},
    )
    assert got == {"blocks": ["now"]}
    plugin = host.plugins["dev_weather"]
    # offering a block makes it a static_inject plugin, so a new registration
    assert "static_inject" in plugin.get_supported_actions()
    assert await plugin.get_static_injection() == {"ext_dev_weather_now": "Sunny, 21 C"}
    assert ("ext_dev_weather_now", "[Weather]", None) in _extension_blocks()
    assert _unrendered_injection_keys(["ext_dev_weather_now", "nobody"]) == ["nobody"]
    assert context_blocks.keys() == {"ext_dev_weather_now"}
    assert host.log == [
        "register dev_weather",
        "unregister dev_weather",
        "register dev_weather",
    ]


@pytest.mark.asyncio
async def test_updating_the_text_does_not_register_again_but_clearing_does(
    env: tuple[Env, FakeHost],
) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call("actions.provide", actions=WEATHER)
    await client.call(
        "actions.inject", blocks={"now": {"heading": "Weather", "text": "a"}}
    )
    registered = len(host.log)
    await client.call(
        "actions.inject", blocks={"now": {"heading": "Weather", "text": "b"}}
    )
    assert len(host.log) == registered  # same plugin, new text
    plugin = host.plugins["dev_weather"]
    assert await plugin.get_static_injection() == {"ext_dev_weather_now": "b"}
    await client.call("actions.inject", blocks={})
    assert "static_inject" not in host.plugins["dev_weather"].get_supported_actions()
    assert await host.plugins["dev_weather"].get_static_injection() == {}


@pytest.mark.asyncio
async def test_an_extension_with_only_a_block_needs_no_declared_actions(
    env: tuple[Env, FakeHost],
) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS, actions=())
    await client.call(
        "actions.inject", blocks={"home": {"heading": "Home", "text": "lights on"}}
    )
    plugin = host.plugins["dev_weather"]
    assert set(plugin.get_supported_actions()) == {"static_inject"}


@pytest.mark.asyncio
async def test_providing_actions_keeps_the_blocks(env: tuple[Env, FakeHost]) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call(
        "actions.inject", blocks={"now": {"heading": "Weather", "text": "a"}}
    )
    await client.call("actions.provide", actions=WEATHER)
    plugin = host.plugins["dev_weather"]
    assert await plugin.get_static_injection() == {"ext_dev_weather_now": "a"}
    assert {"get_forecast", "static_inject"} <= set(plugin.get_supported_actions())


@pytest.mark.asyncio
async def test_the_blocks_go_with_the_extension(env: tuple[Env, FakeHost]) -> None:
    from core import context_blocks

    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call(
        "actions.inject", blocks={"now": {"heading": "Weather", "text": "a"}}
    )
    await e.gateway.sessions["dev/weather"].close()
    for _ in range(50):
        if not context_blocks.keys():
            break
        await asyncio.sleep(0.02)
    assert context_blocks.keys() == frozenset() and host.plugins == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"now": "text"},
        {"now": {"heading": "", "text": "x"}},
        {"now": {"heading": "A [b]", "text": "x"}},
        {"now": {"heading": "Line\nbreak", "text": "x"}},
        {"now": {"heading": "W", "text": 5}},
        {"Bad Name": {"heading": "W", "text": "x"}},
        {f"b{i}": {"heading": "W", "text": "x"} for i in range(9)},
    ],
)
def test_blocks_that_are_off_are_refused(bad: dict[str, Any]) -> None:
    from core.extensions.actions import clean_blocks

    with pytest.raises(RpcError):
        clean_blocks(bad)


def test_a_long_text_is_cut_not_refused() -> None:
    from core.extensions.actions import MAX_BLOCK_TEXT, clean_blocks

    got = clean_blocks({"n": {"heading": "W", "text": "x" * 9000}})
    assert len(got["n"].text) == MAX_BLOCK_TEXT and got["n"].heading == "[W]"


# ------------------------------------------------- when / supersedes (the house blocks)


@pytest.mark.asyncio
async def test_a_block_rides_only_the_turns_it_says(env: tuple[Env, FakeHost]) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call(
        "actions.inject",
        blocks={
            "always": {"heading": "A", "text": "a"},
            "chat": {"heading": "B", "text": "b", "when": "chat"},
            "beat": {"heading": "C", "text": "c", "when": "beat"},
        },
    )
    plugin = host.plugins["dev_weather"]
    chat = await plugin.get_static_injection(None, {})
    assert set(chat) == {"ext_dev_weather_always", "ext_dev_weather_chat"}
    beat_by_context = await plugin.get_static_injection(None, {"grillo_beat": True})
    assert set(beat_by_context) == {"ext_dev_weather_always", "ext_dev_weather_beat"}
    beat_by_message = await plugin.get_static_injection(
        SimpleNamespace(grillo_beat=True), None
    )
    assert set(beat_by_message) == set(beat_by_context)


@pytest.mark.asyncio
async def test_a_block_that_supersedes_drops_the_built_in_text(
    env: tuple[Env, FakeHost],
) -> None:
    from core.prompt_engine import _apply_plugin_block_supersedes

    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call(
        "actions.inject",
        blocks={"wx": {"heading": "Weather", "text": "rain", "supersedes": "weather"}},
    )
    section = {"ext_dev_weather_wx": "rain", "weather": "wttr.in text", "location": "x"}
    assert _apply_plugin_block_supersedes(section, section.keys()) == ["weather"]
    assert section == {"ext_dev_weather_wx": "rain", "location": "x"}


@pytest.mark.parametrize(
    "bad",
    [
        {"n": {"heading": "W", "when": "sometimes"}},
        {"n": {"heading": "W", "supersedes": "persona"}},
    ],
)
def test_when_and_supersedes_are_a_closed_list(bad: dict[str, Any]) -> None:
    from core.extensions.actions import clean_blocks

    with pytest.raises(RpcError):
        clean_blocks(bad)


# --------------------------------------------------------- files an action made


class FakeMedia:
    def __init__(self, fail: bool = False) -> None:
        self.fail, self.seen = fail, []

    async def import_inbound(self, extension_id: str, items: list[dict[str, Any]]):
        self.seen.append((extension_id, items))
        if self.fail:
            raise RuntimeError("outside its data directory")
        return [
            {
                "path": f"/core/media/{i}.png",
                "mime_type": "image/png",
                "filename": "x.png",
                "size": 1,
            }
            for i, _ in enumerate(items)
        ]


def plugin_with_media(session: FakeSession, media: Any) -> RemoteActionPlugin:
    specs = clean_specs(WEATHER, ("get_forecast", "clear_cache"))
    return RemoteActionPlugin(session, specs, "Weather", media=lambda: media)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_files_the_extension_made_come_back_as_the_cores_own_copies() -> None:
    media = FakeMedia()
    session = FakeSession(
        {
            "status": "success",
            "message": "done",
            "files": [{"path": "/data/ext/p.png", "mime_type": "image/png"}, "junk"],
        }
    )
    out = await plugin_with_media(session, media).execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}}
    )
    assert out["files"] == [
        {"path": "/core/media/0.png", "mime_type": "image/png", "filename": "x.png"}
    ]
    assert "send_message" in out["note"] and out["status"] == "success"
    ext_id, items = media.seen[0]
    assert ext_id == "dev/weather" and items[0]["path"] == "/data/ext/p.png"


@pytest.mark.asyncio
async def test_files_that_cannot_be_taken_fail_the_action_instead_of_vanishing() -> (
    None
):
    session = FakeSession(
        {"status": "success", "message": "done", "files": [{"path": "/etc/passwd"}]}
    )
    out = await plugin_with_media(session, FakeMedia(fail=True)).execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}}
    )
    assert out["status"] == "failed" and "could not be taken" in out["message"]
    assert "files" not in out


@pytest.mark.asyncio
async def test_at_most_four_files_are_taken_and_none_without_a_media_bridge() -> None:
    media = FakeMedia()
    many = {"status": "success", "files": [{"path": f"/d/{i}"} for i in range(9)]}
    await plugin_with_media(FakeSession(many), media).execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}}
    )
    assert len(media.seen[0][1]) == 4
    out = await plugin(FakeSession(many)).execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}}
    )
    assert out["status"] == "failed" and "files" not in out


@pytest.mark.asyncio
async def test_the_extension_is_told_when_the_synth_is_on_its_own_beat() -> None:
    session = FakeSession({"status": "success"})
    p = plugin(session)
    await p.execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}},
        context={"grillo_beat": True, "beat_type": "morning"},
    )
    await p.execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}},
        original_message=SimpleNamespace(grillo_beat=True, beat_type="dream"),
    )
    assert session.calls[0][1]["turn"]["beat"] is True
    assert session.calls[0][1]["turn"]["beat_type"] == "morning"
    assert session.calls[1][1]["turn"]["beat"] is True
    assert session.calls[1][1]["turn"]["beat_type"] == "dream"


@pytest.mark.asyncio
async def test_a_beat_block_can_be_narrowed_to_some_kinds_of_beat(
    env: tuple[Env, FakeHost],
) -> None:
    e, host = env
    client = await connect(e, CAP_ACTIONS)
    await client.call(
        "actions.inject",
        blocks={
            "house": {
                "heading": "Home",
                "text": "lights on",
                "when": "beat",
                "beat_types": ["morning"],
            }
        },
    )
    plugin_ = host.plugins["dev_weather"]
    assert await plugin_.get_static_injection(
        None, {"grillo_beat": True, "beat_type": "morning"}
    )
    assert not await plugin_.get_static_injection(
        None, {"grillo_beat": True, "beat_type": "dream"}
    )
    assert not await plugin_.get_static_injection(None, {})  # a chat turn


@pytest.mark.asyncio
async def test_data_is_passed_to_the_model_and_a_huge_one_is_not() -> None:
    session = FakeSession(
        {"status": "ok", "message": "m", "data": {"count": 3, "when": object.__name__}}
    )
    out = await plugin(session).execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}}
    )
    assert out["data"] == {"count": 3, "when": "object"}
    huge = FakeSession({"status": "ok", "data": {"blob": "x" * 70000}})
    out = await plugin(huge).execute_action(
        {"type": "get_forecast", "payload": {"city": "x"}}
    )
    assert "data" not in out and out["status"] == "ok"


def test_loose_field_types_and_the_repeatable_flag() -> None:
    specs = clean_specs(
        {
            "poll": {
                "repeatable": True,
                "fields": {
                    "data": {"type": "object", "optional": True},
                    "any": {"type": "any", "optional": True},
                    "list": {"type": "array", "optional": True},
                },
            },
            "once": {},
        },
        ("poll", "once"),
    )
    p = RemoteActionPlugin(FakeSession(), specs, "P")  # type: ignore[arg-type]
    actions = p.get_supported_actions()
    assert actions["poll"]["repeatable"] is True and "repeatable" not in actions["once"]
    assert p.validate_payload("poll", {"data": {"a": 1}, "any": 5, "list": [1]}) == []
    assert p.validate_payload("poll", {"data": "x", "list": 3}) == [
        "payload.data must be a object",
        "payload.list must be a array",
    ]


def test_beat_types_accept_wildcards_and_ignore_case() -> None:
    from core.extensions.actions import _beat_matches

    assert _beat_matches("Morning_Check", ("morning*",))
    assert not _beat_matches("dream", ("morning*", "evening"))
    assert _beat_matches("anything", ())


# ------------------------------------------------------------ files given to an action


class FakeStaged:
    def __init__(
        self, items: list[dict[str, Any]], rejected: list[tuple[str, str]]
    ) -> None:
        self.items, self.rejected, self.cleaned = items, rejected, False

    def cleanup(self) -> None:
        self.cleaned = True


class StagingMedia:
    """The Core's outbound staging: a sandbox rule, then a copy in the extension's directory."""

    def __init__(self, refuse: tuple[str, ...] = ()) -> None:
        self.refuse, self.staged = refuse, []

    async def stage_outbound(self, extension_id: str, paths: list[str]) -> FakeStaged:
        return await self.stage_input(extension_id, paths)

    async def stage_input(self, extension_id: str, paths: list[str]) -> FakeStaged:
        path = paths[0]
        if path in self.refuse:
            got = FakeStaged([], [(path, "outside the allowed folders")])
        else:
            got = FakeStaged([{"path": f"/ext-data/outbox/0_{Path(path).name}"}], [])
        self.staged.append(got)
        return got


FILE_SPECS = {
    "read_pdf": {
        "description": "Read a PDF.",
        "fields": {
            "path": {"type": "file"},
            "title": {"type": "string", "optional": True},
        },
    }
}


def file_plugin(session: FakeSession, media: Any) -> RemoteActionPlugin:
    specs = clean_specs(FILE_SPECS, ("read_pdf",))
    return RemoteActionPlugin(session, specs, "Reader", media=lambda: media)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_file_field_is_checked_copied_and_removed_after_the_call() -> None:
    media = StagingMedia()
    session = FakeSession({"status": "success"})
    out = await file_plugin(session, media).execute_action(
        {"type": "read_pdf", "payload": {"path": "/agent/books/a.pdf", "title": "A"}}
    )
    assert out["status"] == "success"
    (call,) = session.calls
    # the extension gets its own copy, never the model's path
    assert call[1]["payload"] == {"path": "/ext-data/outbox/0_a.pdf", "title": "A"}
    assert media.staged[0].cleaned is True


@pytest.mark.asyncio
async def test_a_path_the_sandbox_refuses_never_reaches_the_extension() -> None:
    media = StagingMedia(refuse=("/home/me/.env",))
    session = FakeSession({"status": "success"})
    out = await file_plugin(session, media).execute_action(
        {"type": "read_pdf", "payload": {"path": "/home/me/.env"}}
    )
    assert out["status"] == "failed" and "outside the allowed folders" in out["message"]
    assert session.calls == [] and media.staged[0].cleaned is True


@pytest.mark.asyncio
async def test_the_copy_is_removed_even_when_the_extension_fails() -> None:
    media = StagingMedia()
    out = await file_plugin(FakeSession(error="boom"), media).execute_action(
        {"type": "read_pdf", "payload": {"path": "/agent/a.pdf"}}
    )
    assert out["status"] == "failed" and media.staged[0].cleaned is True


@pytest.mark.asyncio
async def test_without_a_media_bridge_a_file_field_fails_instead_of_passing_the_raw_path() -> (
    None
):
    session = FakeSession({"status": "success"})
    out = await file_plugin(session, None).execute_action(
        {"type": "read_pdf", "payload": {"path": "/agent/a.pdf"}}
    )
    assert out["status"] == "failed" and session.calls == []


def test_a_file_field_shows_as_a_path_in_the_prompt_and_is_validated_as_text() -> None:
    p = file_plugin(FakeSession(), None)
    shown = p.get_prompt_instructions("read_pdf")["payload"]["path"]
    assert shown["type"] == "string" and "path of a file" in shown["description"]
    assert p.validate_payload("read_pdf", {"path": 3}) == [
        "payload.path must be a file"
    ]
    assert p.validate_payload("read_pdf", {"path": "/x.pdf"}) == []


def test_the_declared_action_schema_keeps_each_fields_type_and_description() -> None:
    """The registry and an engine that follows the manifest read this schema: a bare list of
    field names typed every field ``string``, and an integer arrived as ``"4000"``."""
    specs = clean_specs(
        {
            "read": {
                "description": "Read it.",
                "fields": {
                    "path": {"type": "file", "description": "The document."},
                    "max_chars": {
                        "type": "integer",
                        "optional": True,
                        "description": "Characters in one part.",
                    },
                    "anything": {"type": "any", "optional": True},
                },
            }
        },
        ("read",),
    )
    action = RemoteActionPlugin(FakeSession(), specs, "Docs").get_supported_actions()[
        "read"
    ]  # type: ignore[arg-type]
    schema = action["schema"]
    assert schema["required"] == ["path"]
    assert schema["properties"]["path"]["type"] == "string"
    assert "path of a file" in schema["properties"]["path"]["description"]
    assert schema["properties"]["max_chars"] == {
        "type": "integer",
        "description": "Characters in one part.",
    }
    assert "type" not in schema["properties"]["anything"]
    assert action["brief"] == "Read it."


def test_the_declared_schema_survives_the_core_converter() -> None:
    from core.action_schema_converter import normalize_action_schema

    specs = clean_specs(
        {
            "r": {
                "description": "d",
                "fields": {"n": {"type": "integer", "optional": True}},
            }
        },
        ("r",),
    )
    raw = RemoteActionPlugin(FakeSession(), specs, "D").get_supported_actions()["r"]  # type: ignore[arg-type]
    assert (
        normalize_action_schema("r", raw)["schema"]["properties"]["n"]["type"]
        == "integer"
    )
