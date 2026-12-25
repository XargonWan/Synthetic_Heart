"""Voice delivery tags: docs, prompt block, cleanup and engine dialect."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from core.action_parser import _add_core_injections
from core.external_endpoints.bridges.vox_bridge import ExternalVoxEngine
from core.prompt_engine import (
    _PLUGIN_CONTEXT_BLOCKS,
    _build_context_summary,
    _unrendered_injection_keys,
)
from core.voice_tags import (
    ALL_BRACKET_TAGS,
    SCOPED_TAGS,
    VoiceTagTarget,
    voice_delivery_tags_block,
)
from core.voice_tags import prompt as voice_prompt
from plugins.vox_plugin.vox_plugin import _clean_tts_text

DOC = Path(__file__).resolve().parents[1] / "docs" / "fish_audio_emotion_tags.md"


class _FakeEngine:
    def __init__(self, dialect: str | None, model: str = "s2.1-pro-free") -> None:
        self.dialect = dialect
        self.model = model

    def voice_tag_dialect(self) -> str | None:
        return self.dialect

    def active_model_id(self) -> str:
        return self.model


def test_documentation_lists_every_documented_tag() -> None:
    doc = DOC.read_text(encoding="utf-8")
    for tag in ALL_BRACKET_TAGS:
        assert f"`[{tag}]`" in doc, f"missing bracket tag {tag!r} from docs"
    for tag in SCOPED_TAGS:
        assert f"<{tag}>" in doc, f"missing scoped tag {tag!r} from docs"


def test_prompt_block_lists_all_tags_for_bracket_only_model() -> None:
    block = voice_delivery_tags_block(
        [VoiceTagTarget("fish-audio", _FakeEngine("fish"))]
    )
    assert "canonical Fish Audio delivery cues" in block
    assert "Fish Audio text-to-speech is active" not in block
    assert "first sentence" in block
    for tag in ALL_BRACKET_TAGS:
        assert f"[{tag}]" in block
    assert "<whisper>" not in block
    assert "Any short natural-language direction" not in block


def test_prompt_block_adds_scoped_tags_for_s3_model() -> None:
    block = voice_delivery_tags_block(
        [VoiceTagTarget("fish-audio", _FakeEngine("fish", "s3-pro-free"))]
    )
    for tag in SCOPED_TAGS:
        assert f"<{tag}>...</{tag}>" in block


def test_prompt_block_appears_for_kitten_tts2_and_not_older_kitten() -> None:
    full = voice_delivery_tags_block(
        [VoiceTagTarget("kitten", _FakeEngine("kitten", "kitten-tts-2-latest"))]
    )
    assert "[happy]" in full
    assert "<emphasis>...</emphasis>" in full

    old = voice_delivery_tags_block(
        [VoiceTagTarget("kitten", _FakeEngine("kitten", "kitten-tts-2-mini"))]
    )
    assert old == ""


def test_prompt_block_absent_when_every_target_is_plain() -> None:
    assert voice_delivery_tags_block([VoiceTagTarget("plain", _FakeEngine(None))]) == ""
    assert voice_delivery_tags_block([]) == ""


def test_core_injection_is_conditional_on_tag_capable_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        voice_prompt,
        "_configured_voice_targets",
        lambda: [VoiceTagTarget("fish-audio", _FakeEngine("fish"))],
    )
    injections = _add_core_injections({})
    assert "voice_delivery_tags" in injections
    assert "[happy]" in injections["voice_delivery_tags"]

    monkeypatch.setattr(
        voice_prompt,
        "_configured_voice_targets",
        lambda: [VoiceTagTarget("plain", _FakeEngine(None))],
    )
    assert "voice_delivery_tags" not in _add_core_injections({})

    monkeypatch.setattr(voice_prompt, "_configured_voice_targets", list)
    assert "voice_delivery_tags" not in _add_core_injections({})


def test_voice_tags_block_is_rendered_and_known_to_drop_detector() -> None:
    keys = [key for key, _heading, _legacy in _PLUGIN_CONTEXT_BLOCKS]
    assert "voice_delivery_tags" in keys
    assert "fish_voice_tags" not in keys
    assert _unrendered_injection_keys({"voice_delivery_tags"}) == []

    summary = _build_context_summary(
        {"voice_delivery_tags": "[happy] Hello.", "date": "2026-12-23"}
    )
    assert "[Voice delivery tags]" in summary
    assert "[happy] Hello." in summary


def test_clean_tts_text_preserves_markup_for_canonical_parse() -> None:
    text = "Hello [happy] world."
    assert (
        _clean_tts_text(text, preserve_bracket_tags=True, preserve_scoped_tags=True)
        == text
    )
    assert _clean_tts_text(text) == "Hello happy world."


def test_clean_tts_text_preserves_scoped_markup_when_requested() -> None:
    text = "Say <whisper>this</whisper> now."
    assert (
        _clean_tts_text(text, preserve_bracket_tags=True, preserve_scoped_tags=True)
        == text
    )
    stripped = _clean_tts_text(text, preserve_bracket_tags=True)
    assert "<whisper>" not in stripped


def test_clean_tts_text_keeps_normal_emoji_cleanup() -> None:
    assert (
        _clean_tts_text("Hi 😊 [happy] there!", preserve_bracket_tags=True)
        == "Hi [happy] there!"
    )


def test_external_vox_engine_reports_native_tag_dialect() -> None:
    endpoint = SimpleNamespace(
        name="fish-audio",
        display_label="",
        protocol=SimpleNamespace(value="fish"),
        extra_config={"tts_model": "s2.1-pro-free"},
        default_model="s3-pro-free",
        available_models=[],
    )
    engine = ExternalVoxEngine(endpoint, None)
    assert engine.voice_tag_dialect() == "fish"

    endpoint.protocol = SimpleNamespace(value="kitten")
    assert engine.voice_tag_dialect() == "kitten"

    endpoint.protocol = SimpleNamespace(value="openai")
    assert engine.voice_tag_dialect() is None
