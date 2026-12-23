"""Fish Audio delivery tags: docs, prompt injection and speech cleanup."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core import fish_voice_tags
from core.action_parser import _add_core_injections
from core.external_endpoints.bridges.vox_bridge import ExternalVoxEngine
from core.prompt_engine import (
    _PLUGIN_CONTEXT_BLOCKS,
    _build_context_summary,
    _unrendered_injection_keys,
)
from plugins.vox_plugin.vox_plugin import _clean_tts_text

DOC = Path(__file__).resolve().parents[1] / "docs" / "fish_audio_emotion_tags.md"


class _FakeFishEngine:
    def __init__(self, model: str = "s2.1-pro-free") -> None:
        self.model = model

    def supports_inline_speech_tags(self) -> bool:
        return True

    def supports_scoped_speech_tags(self) -> bool:
        return self.model in fish_voice_tags.SCOPED_MODEL_TIERS

    def active_model_id(self) -> str:
        return self.model


def test_documentation_lists_every_documented_tag() -> None:
    doc = DOC.read_text(encoding="utf-8")
    for tag in fish_voice_tags.ALL_BRACKET_TAGS:
        assert f"`[{tag}]`" in doc, f"missing bracket tag {tag!r} from docs"
    for tag in fish_voice_tags.SCOPED_TAGS:
        assert f"<{tag}>" in doc, f"missing scoped tag {tag!r} from docs"


def test_prompt_block_lists_all_tags_for_bracket_only_model() -> None:
    block = fish_voice_tags.fish_voice_tags_block(_FakeFishEngine())
    assert "Fish Audio text-to-speech is active on model s2.1-pro-free" in block
    assert "first sentence" in block
    for tag in fish_voice_tags.ALL_BRACKET_TAGS:
        assert f"[{tag}]" in block
    assert "<whisper>" not in block


def test_prompt_block_adds_scoped_tags_for_s3_model() -> None:
    block = fish_voice_tags.fish_voice_tags_block(_FakeFishEngine("s3-pro-free"))
    for tag in fish_voice_tags.SCOPED_TAGS:
        assert f"<{tag}>...</{tag}>" in block


def test_core_injection_is_conditional_on_active_fish_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        fish_voice_tags,
        "_active_vox_engine",
        lambda: _FakeFishEngine(),
    )
    injections = _add_core_injections({})
    assert "fish_voice_tags" in injections
    assert "[happy]" in injections["fish_voice_tags"]

    monkeypatch.setattr(fish_voice_tags, "_active_vox_engine", lambda: None)
    assert "fish_voice_tags" not in _add_core_injections({})

    monkeypatch.setattr(
        fish_voice_tags,
        "_active_vox_engine",
        lambda: SimpleNamespace(supports_inline_speech_tags=lambda: False),
    )
    assert "fish_voice_tags" not in _add_core_injections({})


def test_voice_tags_block_is_rendered_and_known_to_drop_detector() -> None:
    keys = [key for key, _heading, _legacy in _PLUGIN_CONTEXT_BLOCKS]
    assert "fish_voice_tags" in keys
    assert _unrendered_injection_keys({"fish_voice_tags"}) == []

    summary = _build_context_summary(
        {"fish_voice_tags": "[happy] Hello.", "date": "2026-12-23"}
    )
    assert "[Voice delivery tags]" in summary
    assert "[happy] Hello." in summary


def test_clean_tts_text_preserves_brackets_for_fish_and_strips_for_others() -> None:
    text = "Hello [happy] world."

    assert _clean_tts_text(text, preserve_bracket_tags=True) == text
    assert _clean_tts_text(text) == "Hello happy world."


def test_clean_tts_text_preserves_scoped_tags_only_when_requested() -> None:
    text = "Say <whisper>this</whisper> now."
    assert (
        _clean_tts_text(text, preserve_bracket_tags=True, preserve_scoped_tags=True)
        == text
    )

    stripped = _clean_tts_text(text, preserve_bracket_tags=True)
    assert "<whisper>" not in stripped
    assert "</whisper>" not in stripped


def test_clean_tts_text_keeps_normal_emoji_cleanup() -> None:
    assert (
        _clean_tts_text("Hi 😊 [happy] there!", preserve_bracket_tags=True)
        == "Hi [happy] there!"
    )


def test_external_vox_engine_reports_fish_tag_support(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = SimpleNamespace(
        name="fish-audio",
        display_label="",
        protocol=SimpleNamespace(value="fish"),
        extra_config={"tts_model": "s2.1-pro-free"},
        default_model="s3-pro-free",
        available_models=[],
    )
    engine = ExternalVoxEngine(endpoint, None)
    monkeypatch.setattr(engine, "_runtime_selected_model", lambda: None)

    assert engine.supports_inline_speech_tags() is True
    assert engine.active_model_id() == "s2.1-pro-free"
    assert engine.supports_scoped_speech_tags() is False

    endpoint.extra_config["tts_model"] = "s3-pro-free"
    assert engine.supports_scoped_speech_tags() is True

    endpoint.protocol = SimpleNamespace(value="openai")
    assert engine.supports_inline_speech_tags() is False
    assert engine.supports_scoped_speech_tags() is False
