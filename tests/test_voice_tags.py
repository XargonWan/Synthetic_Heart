"""Canonical voice-tag parser, adapters and per-candidate Vox dispatch."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from core.voice_tags import (
    ALL_BRACKET_TAGS,
    INTENSITY_MODIFIERS,
    CanonicalSpeech,
    SCOPED_MODEL_TIERS,
    translate_for_engine,
)
from core.voice_tags import registry as voice_registry
from core.voice_tags.adapters.kitten import KITTEN_EMOTION_MAP
from core.voice_tags.canonical import EMOTIONS


class _Engine:
    def __init__(self, dialect: str | None, model: str | None = None) -> None:
        self.dialect = dialect
        self.model = model

    def voice_tag_dialect(self) -> str | None:
        return self.dialect

    def active_model_id(self) -> str | None:
        return self.model


def _translate(text: str, dialect: str | None, model: str | None = None) -> str:
    return translate_for_engine(_Engine(dialect, model), text).text


def test_parser_recognizes_every_canonical_bracket_cue() -> None:
    for tag in ALL_BRACKET_TAGS:
        speech = CanonicalSpeech.parse(f"Start [{tag}] end.")
        assert speech.plain_text() == "Start end."
        assert any(
            getattr(node, "kind", None) in {"emotion", "tone", "sound", "special"}
            for node in speech.nodes
        ), tag
        expected = f"Start [{tag}] end."
        if tag == "whispering":
            expected = "Start <whisper>end.</whisper>"
        assert _translate(f"Start [{tag}] end.", "fish", "s3-pro-free") == expected


def test_fish_scoped_models_rewrite_bracket_whisper_spans() -> None:
    text = (
        "[whispering] With pleasure, my love. [happy] No skyline, no work. "
        "[soft tone] So lie back."
    )
    expected = (
        "<whisper>With pleasure, my love.</whisper> [happy] No skyline, no work. "
        "[soft tone] So lie back."
    )
    for model in SCOPED_MODEL_TIERS:
        assert _translate(text, "fish", model) == expected

    assert (
        _translate("[whispering] Quiet.", "fish", "s2.1-pro-free")
        == "[whispering] Quiet."
    )
    assert (
        _translate("[whisper] Quiet [happy] Now.", "fish", "s3-pro-free")
        == "<whisper>Quiet</whisper> [happy] Now."
    )
    assert (
        _translate(
            "Say [whispering] this softly. [happy] Then normal.",
            "fish",
            "drama-3",
        )
        == "Say <whisper>this softly.</whisper> [happy] Then normal."
    )
    assert (
        _translate(
            "[whispering] Quiet. [whispering] Still quiet.",
            "fish",
            "s3-pro-free",
        )
        == "<whisper>Quiet.</whisper> <whisper>Still quiet.</whisper>"
    )
    assert (
        _translate("[whispering]   [happy] Now.", "fish", "s3-pro-free")
        == "[happy] Now."
    )
    assert (
        _translate(
            "Keep <whisper>this</whisper> and [whispering] that. [happy] Done.",
            "fish",
            "s3-pro-free",
        )
        == "Keep <whisper>this</whisper> and <whisper>that.</whisper> [happy] Done."
    )


def test_parser_recognizes_finite_intensity_modifiers() -> None:
    for modifier in INTENSITY_MODIFIERS:
        text = f"Start [{modifier} happy] end."
        speech = CanonicalSpeech.parse(text)
        assert speech.plain_text() == "Start end."
        assert _translate(text, "fish", "s2-pro") == text
        assert _translate(text, "kitten", "kitten-tts-2-latest") == (
            "[joyful] Start end."
        )


def test_parser_handles_scoped_spans_and_unmatched_tags() -> None:
    speech = CanonicalSpeech.parse(
        "Say <whisper>this</whisper> and <emphasis>now</emphasis>."
    )
    assert speech.plain_text() == "Say this and now."

    # Unmatched markers are stripped without losing their wrapped words.
    assert _translate("Say <whisper>this now.", "plain") == "Say this now."
    assert _translate("Say </whisper>this now.", "plain") == "Say this now."


def test_parser_drops_alphabetic_unknown_cues_but_keeps_numeric_brackets() -> None:
    speech = CanonicalSpeech.parse(
        "[happy] Read section [3] [tired, end of a long shift] <whisper>now</whisper>."
    )
    assert speech.plain_text() == "Read section 3 now."
    assert (
        _translate(
            "[happy] Read section [3] [tired, end of a long shift] <whisper>now</whisper>.",
            "fish",
            "s3-pro-free",
        )
        == "[happy] Read section [3] [tired, end of a long shift] <whisper>now</whisper>."
    )
    assert (
        _translate(
            "[happy] Read section [3] [tired, end of a long shift] <whisper>now</whisper>.",
            "fish",
            "s2.1-pro-free",
        )
        == "[happy] Read section [3] [tired, end of a long shift] now."
    )


def test_plain_adapter_strips_all_markup_and_keeps_words() -> None:
    text = (
        "[happy] Hello, <whisper>friend</whisper>. "
        "[break] <emphasis>stay</emphasis> a while [sighing]."
    )
    assert _translate(text, None) == "Hello, friend. stay a while."
    assert _translate(text, "plain") == _translate(text, None)


def test_fish_adapter_keeps_bracket_tags_and_gates_scoped_spans() -> None:
    text = "[happy] Hello <whisper>friend</whisper>. [sighing]"
    assert _translate(text, "fish", "s2.1-pro-free") == (
        "[happy] Hello friend. [sighing]"
    )
    for model in SCOPED_MODEL_TIERS:
        assert _translate(text, "fish", model) == text


def test_kitten_emotion_map_covers_all_49_fish_emotions() -> None:
    allowed = {
        "joyful",
        "sad",
        "angry",
        "excited",
        "nervous",
        "contemplative",
        "stern",
        "surprised",
        "tender",
        "mundane",
    }
    assert set(KITTEN_EMOTION_MAP) == set(EMOTIONS)
    assert set(KITTEN_EMOTION_MAP.values()) <= allowed
    for fish, kitten in KITTEN_EMOTION_MAP.items():
        assert (
            _translate(f"[{fish}] Hello.", "kitten", "kitten-tts-2-latest")
            == f"[{kitten}] Hello."
        )


def test_kitten_moves_mid_sentence_emotion_to_sentence_start() -> None:
    text = "Hello [sad] there. [happy] Good. [angry] No."
    assert _translate(text, "kitten", "kitten-tts-2-latest") == (
        "[sad] Hello there. [joyful] Good. [angry] No."
    )


def test_kitten_uses_first_emotion_in_a_sentence_only() -> None:
    speech = CanonicalSpeech.parse("[happy] Hi [sad] there. Next.")
    translation = translate_for_engine(_Engine("kitten", "kitten-tts-2-latest"), speech)
    assert translation.text == "[joyful] Hi there. Next."
    assert "[sad]" in translation.dropped


def test_kitten_sound_events_and_pauses() -> None:
    text = (
        "[laughing] I knew it! [chuckling] Maybe. "
        "[sobbing] No. [sighing] Fine. [gasping] What? "
        "[break] Wait. [long-break] Okay. [yawning] Tired."
    )
    assert _translate(text, "kitten", "kitten-tts-2-latest") == (
        "<laugh> I knew it! <giggle> Maybe. <sob> No. <sigh> Fine. "
        "<gasp> What? <pause> Wait. <pause> Okay. Tired."
    )


def test_kitten_emphasis_length_and_plain_content_rules() -> None:
    assert (
        _translate(
            "This is <emphasis>really</emphasis> good.",
            "kitten",
            "kitten-tts-2-latest",
        )
        == "This is (((really))) good."
    )
    assert (
        _translate(
            "This is <stress>really</stress> good.",
            "kitten",
            "kitten-tts-2-latest",
        )
        == "This is (((really))) good."
    )
    exact = "x" * 80
    too_long = "x" * 81
    assert (
        _translate(f"<emphasis>{exact}</emphasis>", "kitten", "kitten-tts-2-latest")
        == f"((({exact})))"
    )
    assert (
        _translate(f"<emphasis>{too_long}</emphasis>", "kitten", "kitten-tts-2-latest")
        == too_long
    )
    assert (
        _translate(
            "A <emphasis><soft>nested</soft></emphasis> B.",
            "kitten",
            "kitten-tts-2-latest",
        )
        == "A nested B."
    )
    assert (
        _translate(
            "No (parentheses) <emphasis>inside</emphasis>.",
            "kitten",
            "kitten-tts-2-latest",
        )
        == "No (parentheses) (((inside)))."
    )
    assert (
        _translate(
            "A <emphasis>(inside)</emphasis> B.",
            "kitten",
            "kitten-tts-2-latest",
        )
        == "A (inside) B."
    )


def test_kitten_unwraps_unsupported_scoped_spans_and_drops_tones() -> None:
    text = (
        "[whispering] <whisper>Quiet</whisper> "
        "<soft>please</soft> <fast>now</fast> <slow>go</slow>."
    )
    assert _translate(text, "kitten", "kitten-tts-2-latest") == ("Quiet please now go.")


def test_kitten_old_models_get_plain_text() -> None:
    for model in (
        "kitten-tts-2-mini",
        "kitten-tts-2-nano",
        "kitten-tts-2-pico",
        "kitten-tts-mini-0.8",
        "kitten-tts-mini-0.8",
    ):
        assert (
            _translate(
                "[happy] Hello [laughing] <emphasis>now</emphasis>.",
                "kitten",
                model,
            )
            == "Hello now."
        )
    assert _translate("[happy] Hello.", "kitten", None) == "Hello."


def test_unknown_dialect_falls_back_to_plain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(voice_registry, "_WARNED_DIALECTS", set())
    assert _translate("[happy] Hello [sighing].", "not-a-dialect") == "Hello."


def test_kitten_translated_sentences_survive_chunker() -> None:
    from plugins.vox_plugin import _split_sentences

    translated = _translate(
        "[happy] Hello there, friend. [sad] Goodbye for now, friend.",
        "kitten",
        "kitten-tts-2-latest",
    )
    assert _split_sentences(translated) == [
        "[joyful] Hello there, friend.",
        "[sad] Goodbye for now, friend.",
    ]


def _make_plugin(active: str, tmp_path: Path):
    from plugins.vox_plugin import VoxPlugin

    plugin = VoxPlugin.__new__(VoxPlugin)
    plugin._active_engine_name = active
    plugin._engine_settings = {}
    plugin._fallback_to_text = True
    plugin._sentence_chunking_enabled = False
    plugin._output_dir = tmp_path
    plugin._output_dir.mkdir(parents=True, exist_ok=True)
    return plugin


@pytest.mark.asyncio
async def test_fallback_candidate_gets_its_own_native_markup(tmp_path: Path) -> None:
    """The primary fails; the same canonical text reaches fallback Kitten native."""
    import plugins.vox_plugin as vox_mod
    from core.vox_registry import VoxRegistry
    from plugins.vox_base import VoxEngineBase

    captured: list[str] = []
    wav = b"RIFF" + b"\x00" * 36

    class FailingFish(VoxEngineBase):
        def voice_tag_dialect(self) -> str:
            return "fish"

        def active_model_id(self) -> str:
            return "s3-pro-free"

        def generate_tts(self, text, emotion=None, **kwargs):
            return None

    class GoodKitten(VoxEngineBase):
        def voice_tag_dialect(self) -> str:
            return "kitten"

        def active_model_id(self) -> str:
            return "kitten-tts-2-latest"

        def generate_tts(self, text, emotion=None, **kwargs):
            captured.append(text)
            return wav

    reg = VoxRegistry()
    for name, engine in (("fish-audio", FailingFish()), ("kitten", GoodKitten())):
        reg._engine_modules[name] = f"{name}_mod"
        reg._instances[name] = engine

    plugin = _make_plugin("fish-audio", tmp_path)
    with (
        patch("plugins.vox_plugin.VOX_REGISTRY", reg),
        patch.object(
            vox_mod,
            "get_vox_fallback_entries_async",
            new=AsyncMock(return_value=[("kitten", None)]),
        ),
        patch.object(plugin, "_dispatch", new=AsyncMock(return_value=None)),
        patch.object(plugin, "refresh_config"),
    ):
        result = await plugin.speak(
            "[happy] Hello [sighing] there. [sad] Bye.",
            interface_path="synth_webui/s1",
        )

    assert result["status"] == "success"
    assert captured == ["[joyful] Hello <sigh> there. [sad] Bye."]


@pytest.mark.asyncio
async def test_language_override_gets_fish_markup_even_with_kitten_default(
    tmp_path: Path,
) -> None:
    import plugins.vox_plugin as vox_mod
    from core.vox_registry import VoxRegistry
    from plugins.vox_base import VoxEngineBase

    fish_calls: list[tuple[str, dict]] = []
    kitten_calls: list[str] = []
    wav = b"RIFF" + b"\x00" * 36

    class Fish(VoxEngineBase):
        def voice_tag_dialect(self) -> str:
            return "fish"

        def active_model_id(self) -> str:
            return "s2.1-pro-free"

        def generate_tts(self, text, emotion=None, **kwargs):
            fish_calls.append((text, kwargs))
            return wav

    class Kitten(VoxEngineBase):
        def voice_tag_dialect(self) -> str:
            return "kitten"

        def active_model_id(self) -> str:
            return "kitten-tts-2-latest"

        def generate_tts(self, text, emotion=None, **kwargs):
            kitten_calls.append(text)
            return wav

    reg = VoxRegistry()
    for name, engine in (("kitten", Kitten()), ("fish-audio", Fish())):
        reg._engine_modules[name] = f"{name}_mod"
        reg._instances[name] = engine

    plugin = _make_plugin("kitten", tmp_path)
    with (
        patch("plugins.vox_plugin.VOX_REGISTRY", reg),
        patch.object(
            vox_mod,
            "get_vox_language_override_async",
            new=AsyncMock(
                return_value={
                    "engine": "fish-audio",
                    "model": "s3-pro-free",
                    "voice": "maria",
                }
            ),
        ),
        patch.object(plugin, "_dispatch", new=AsyncMock(return_value=None)),
        patch.object(plugin, "refresh_config"),
    ):
        result = await plugin.speak(
            "[sad] Questo è un testo <emphasis>davvero</emphasis> italiano per la prova.",
            interface_path="synth_webui/s1",
        )

    assert result["status"] == "success"
    assert kitten_calls == []
    assert len(fish_calls) == 1
    text, kwargs = fish_calls[0]
    assert text == (
        "[sad] Questo è un testo <emphasis>davvero</emphasis> italiano per la prova."
    )
    assert kwargs["model"] == "s3-pro-free"
    assert kwargs["voice"] == "maria"
