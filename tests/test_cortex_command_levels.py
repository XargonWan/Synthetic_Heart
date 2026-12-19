"""``/cortex`` takes the engine and the model at any level, with parts of names."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core import command_registry as cr

MODELS = ["gemini-2.5-flash", "gemini-2.5-pro", "claude-sonnet", "Qwen3"]


class TestMatchModel:
    def test_exact_wins(self) -> None:
        assert cr._match_model("zen", MODELS, "claude-sonnet") == "claude-sonnet"

    def test_case_is_ignored(self) -> None:
        assert cr._match_model("zen", MODELS, "qwen3") == "Qwen3"

    def test_a_part_of_the_name_is_enough_when_it_is_unique(self) -> None:
        assert cr._match_model("zen", MODELS, "sonnet") == "claude-sonnet"

    def test_an_ambiguous_part_lists_the_candidates(self) -> None:
        with pytest.raises(ValueError) as caught:
            cr._match_model("zen", MODELS, "gemini")
        text = str(caught.value)
        assert "/cortex zen gemini-2.5-flash" in text
        assert "/cortex zen gemini-2.5-pro" in text

    def test_an_unknown_model_lists_what_exists(self) -> None:
        with pytest.raises(ValueError) as caught:
            cr._match_model("zen", MODELS, "nope")
        assert "`gemini-2.5-flash`" in str(caught.value)

    def test_an_engine_without_a_model_list_takes_the_name_as_given(self) -> None:
        assert cr._match_model("zen", [], "whatever") == "whatever"


@pytest.mark.asyncio
class TestTarget:
    async def resolve(self, *args: str) -> tuple[str, str | None]:
        with patch.object(
            cr, "_resolve_cortex_choice", new=AsyncMock(side_effect=lambda c: c)
        ):
            return await cr._resolve_cortex_target(args)

    async def test_engine_only(self) -> None:
        assert await self.resolve("zen") == ("zen", None)

    async def test_engine_and_model(self) -> None:
        assert await self.resolve("zen", "gemini") == ("zen", "gemini")

    async def test_kind_and_engine(self) -> None:
        assert await self.resolve("llm_provider/zen") == ("llm_provider/zen", None)

    async def test_all_three_levels_in_one_word(self) -> None:
        assert await self.resolve("llm_provider/zen/gemini") == (
            "llm_provider/zen",
            "gemini",
        )

    async def test_a_model_with_a_slash_is_kept_whole(self) -> None:
        assert await self.resolve("llm_provider/openrouter/google/gemini-pro") == (
            "llm_provider/openrouter",
            "google/gemini-pro",
        )

    async def test_kind_and_engine_with_the_model_as_a_second_word(self) -> None:
        assert await self.resolve("llm_provider/zen", "gemini") == (
            "llm_provider/zen",
            "gemini",
        )


@pytest.mark.asyncio
async def test_the_command_switches_the_engine_and_a_part_of_a_model_name() -> None:
    instance = MagicMock()
    instance.get_supported_models.return_value = ["gemini-2.5-flash", "qwen3"]
    registry = MagicMock()
    registry.get_engine.return_value = instance
    with (
        patch.object(cr, "_resolve_cortex_choice", new=AsyncMock(return_value="zen")),
        patch("core.config.switch_active_cortex_engine", new=AsyncMock()) as switch,
        patch("core.cortex_registry.get_cortex_registry", return_value=registry),
    ):
        reply = await cr.cortex_command("zen", "gemini")
    switch.assert_awaited_with("zen", use_hot_swap=True)
    instance.set_current_model.assert_called_once_with("gemini-2.5-flash")
    assert "model `gemini-2.5-flash`" in reply
