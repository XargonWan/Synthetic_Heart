"""Slash commands are announced by the component that owns them, not by the Core registry."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core import command_registry
from core.media_commands import register_media_command

#: The commands that used to be hard-coded in ``core.command_registry``.
MOVED = ("diary", "block", "unblock", "block_list", "purge_map", "task")


def test_the_core_registry_no_longer_defines_the_moved_commands() -> None:
    for name in (
        *MOVED,
        "vox",
        "auris",
        "iris",
        "live",
    ):
        assert not hasattr(command_registry, f"{name}_command"), name
    text = command_registry.help_command.__code__.co_consts
    assert not any(isinstance(c, str) and "/block" in c for c in text)


@pytest.fixture
def clean_registry():
    saved = dict(command_registry._commands)  # noqa: SLF001
    saved_described = dict(command_registry._descriptions)  # noqa: SLF001
    yield
    command_registry._commands.clear()  # noqa: SLF001
    command_registry._commands.update(saved)  # noqa: SLF001
    command_registry._descriptions.clear()  # noqa: SLF001
    command_registry._descriptions.update(saved_described)  # noqa: SLF001


def test_each_component_announces_its_commands(clean_registry: None) -> None:
    from plugins.agent_plugin.agent_plugin import register_task_command
    from plugins.ai_diary.ai_diary import register_diary_command
    from plugins.blocklist.blocklist import register_blocklist_commands
    from plugins.message_map.message_map import register_purge_map_command

    register_diary_command()
    register_blocklist_commands()
    register_purge_map_command()
    register_task_command()

    described = {
        name: (usage, text)
        for name, usage, text in command_registry.described_commands()
    }
    for name in MOVED:
        assert name in described, name
        assert command_registry.get_handler(name) is not None
        assert described[name][1]


@pytest.mark.asyncio
async def test_block_commands_need_a_user_id(clean_registry: None) -> None:
    from plugins.blocklist.blocklist import block_command, unblock_command

    assert "Use: `/block" in await block_command()
    assert "Use: `/unblock" in await unblock_command("abc")


@pytest.mark.asyncio
async def test_purge_map_counts_days_as_hours_and_reports_what_went(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import plugins.message_map as message_map

    seen: list[int] = []

    async def cleanup(older_than_hours: int = 24) -> int:
        seen.append(older_than_hours)
        return 5

    monkeypatch.setattr(message_map, "cleanup_old_mappings", cleanup)
    assert (
        "Removed 5 mappings older than 3 days"
        in await message_map.purge_map_command("3")
    )
    assert seen == [72]
    assert "Use: `/purge_map" in await message_map.purge_map_command("x")


class FakeEngines:
    def get_available_engines(self) -> list[str]:
        return ["kitten", "other"]


@pytest.mark.asyncio
async def test_a_media_command_lists_the_engines_of_its_registry(
    clean_registry: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.config import config_registry

    monkeypatch.setattr(
        config_registry, "get_value", lambda key, default, value_type=str: "kitten"
    )
    register_media_command("vox", "Vox", "ACTIVE_VOX_ENGINE", FakeEngines(), kind="TTS")
    handler = command_registry.get_handler("vox")
    assert handler is not None
    text = await handler()
    assert "`kitten` ✅" in text and "`other`" in text
    described = {n: d for n, _, d in command_registry.described_commands()}
    assert "TTS" in described["vox"]


@pytest.mark.asyncio
async def test_a_media_command_refuses_an_unknown_engine(
    clean_registry: None,
) -> None:
    register_media_command(
        "auris", "Auris", "ACTIVE_AURIS_ENGINE", FakeEngines(), kind="STT"
    )
    handler = command_registry.get_handler("auris")
    assert handler is not None
    assert "not found" in await handler("nope")


def test_live_announces_itself_when_its_registry_loads() -> None:
    import core.live_registry  # noqa: F401

    assert command_registry.get_handler("live") is not None


class TestMediaLevels:
    """``/vox``, ``/auris``, ``/iris`` and ``/live`` reach every level, like ``/cortex``."""

    @pytest.fixture
    def rig(self, monkeypatch: pytest.MonkeyPatch):
        from core import media_commands
        from core.config import config_registry

        stored: dict[str, str] = {"ACTIVE_VOX_ENGINE": "kitten"}
        models = {"zen": (["gemini-2.5-flash", "gemini-2.5-pro", "qwen3"], "qwen3")}
        monkeypatch.setattr(
            config_registry,
            "get_value",
            lambda key, default, value_type=str: stored.get(key, default),
        )

        async def set_value(key: str, value: str) -> None:
            stored[key] = value

        monkeypatch.setattr(config_registry, "set_value", set_value)

        async def endpoint_models(name: str):
            return models.get(name, ([], None))

        chosen: list[tuple[str, str]] = []

        async def set_model(name: str, model: str) -> None:
            chosen.append((name, model))

        monkeypatch.setattr(media_commands, "_media_endpoint_models", endpoint_models)
        monkeypatch.setattr(media_commands, "_media_set_endpoint_model", set_model)

        async def run(*args: str) -> str:
            return await media_commands._media_command(
                "Vox", "ACTIVE_VOX_ENGINE", ["kitten", "zen"], "disabled", args
            )

        return SimpleNamespace(run=run, stored=stored, chosen=chosen)

    @pytest.mark.asyncio
    async def test_list_shows_every_engine_with_its_models(self, rig) -> None:
        text = await rig.run("list")
        assert "`kitten` ✅" in text and "`zen`" in text
        assert "- `qwen3` ✅" in text and "- `gemini-2.5-pro`" in text

    @pytest.mark.asyncio
    async def test_a_part_of_a_model_name_is_enough_when_unique(self, rig) -> None:
        text = await rig.run("zen", "qwen")
        assert "switched to `zen` model `qwen3`" in text
        assert rig.stored["ACTIVE_VOX_ENGINE"] == "zen"
        assert rig.chosen == [("zen", "qwen3")]

    @pytest.mark.asyncio
    async def test_an_ambiguous_part_lists_the_candidates(self, rig) -> None:
        text = await rig.run("zen", "gemini")
        assert "/vox zen gemini-2.5-flash" in text and "/vox zen gemini-2.5-pro" in text
        assert rig.chosen == []

    @pytest.mark.asyncio
    async def test_engine_and_model_in_one_word(self, rig) -> None:
        text = await rig.run("zen/qwen3")
        assert "switched to `zen` model `qwen3`" in text

    @pytest.mark.asyncio
    async def test_a_model_that_does_not_exist_says_what_does(self, rig) -> None:
        text = await rig.run("zen", "nope")
        assert "not found for `zen`" in text and "`qwen3`" in text
