"""Fish Audio inline voice-delivery tags and their conditional prompt block."""

from __future__ import annotations

from typing import Any

BASIC_EMOTIONS: tuple[str, ...] = (
    "happy",
    "sad",
    "angry",
    "excited",
    "calm",
    "nervous",
    "confident",
    "surprised",
    "satisfied",
    "delighted",
    "scared",
    "worried",
    "upset",
    "frustrated",
    "depressed",
    "empathetic",
    "embarrassed",
    "disgusted",
    "moved",
    "proud",
    "relaxed",
    "grateful",
    "curious",
    "sarcastic",
)

ADVANCED_EMOTIONS: tuple[str, ...] = (
    "disdainful",
    "unhappy",
    "anxious",
    "hysterical",
    "indifferent",
    "uncertain",
    "doubtful",
    "confused",
    "disappointed",
    "regretful",
    "guilty",
    "ashamed",
    "jealous",
    "envious",
    "hopeful",
    "optimistic",
    "pessimistic",
    "nostalgic",
    "lonely",
    "bored",
    "contemptuous",
    "sympathetic",
    "compassionate",
    "determined",
    "resigned",
)

TONE_TAGS: tuple[str, ...] = (
    "in a hurry tone",
    "shouting",
    "screaming",
    "whispering",
    "soft tone",
    "emphasis",
)

SOUND_TAGS: tuple[str, ...] = (
    "laughing",
    "chuckling",
    "sobbing",
    "crying loudly",
    "sighing",
    "groaning",
    "panting",
    "gasping",
    "yawning",
    "snoring",
    "clear throat",
)

SPECIAL_TAGS: tuple[str, ...] = (
    "audience laughing",
    "background laughter",
    "crowd laughing",
    "break",
    "long-break",
)

SCOPED_TAGS: tuple[str, ...] = (
    "whisper",
    "emphasis",
    "soft",
    "fast",
    "slow",
    "stress",
    "forceful",
)

SCOPED_MODEL_TIERS: frozenset[str] = frozenset({"s3-pro", "s3-pro-free", "drama-3"})

ALL_BRACKET_TAGS: tuple[str, ...] = (
    BASIC_EMOTIONS + ADVANCED_EMOTIONS + TONE_TAGS + SOUND_TAGS + SPECIAL_TAGS
)


def _bracketed(tags: tuple[str, ...]) -> str:
    return " ".join(f"[{tag}]" for tag in tags)


def _active_vox_engine() -> Any | None:
    """Return the currently active Vox engine instance, or ``None``."""
    try:
        from core.config_manager import config_registry
        from core.vox_registry import VOX_REGISTRY

        name = str(
            config_registry.get_value(
                "ACTIVE_VOX_ENGINE",
                "",
                value_type=str,
                group="plugins",
                component="vox_plugin",
            )
            or ""
        ).strip()
        if not name or name.lower() == "disabled":
            return None
        get_instance = getattr(VOX_REGISTRY, "get_instance", None)
        if callable(get_instance):
            return get_instance(name)
        return VOX_REGISTRY._instances.get(name)  # type: ignore[attr-defined]
    except Exception:
        return None


def _engine_supports_inline_tags(engine: Any) -> bool:
    try:
        checker = getattr(engine, "supports_inline_speech_tags", None)
        return bool(checker()) if callable(checker) else False
    except Exception:
        return False


def active_fish_voice_engine() -> Any | None:
    """Return the active Vox engine when it accepts Fish Audio inline cues."""
    engine = _active_vox_engine()
    if engine is None or not _engine_supports_inline_tags(engine):
        return None
    return engine


def fish_voice_tags_block(engine: Any | None = None) -> str:
    """Build the prompt block for Fish Audio delivery tags.

    Returns an empty string when TTS is disabled or the active Vox engine does
    not accept Fish inline cues. ``engine`` is injectable for tests.
    """
    if engine is None:
        engine = active_fish_voice_engine()
    if engine is None or not _engine_supports_inline_tags(engine):
        return ""

    try:
        model_reader = getattr(engine, "active_model_id", None)
        model = str(model_reader() or "").strip() if callable(model_reader) else ""
    except Exception:
        model = ""
    try:
        scoped_reader = getattr(engine, "supports_scoped_speech_tags", None)
        scoped = bool(scoped_reader()) if callable(scoped_reader) else False
    except Exception:
        scoped = False

    target = f" on model {model}" if model else ""
    lines = [
        (
            f"Fish Audio text-to-speech is active{target}. The spoken audio is "
            "synthesised from your message text. Write Fish Audio delivery cues "
            "inline in the message text as square-bracket tags placed before "
            "the sentence or phrase they apply to. Put a fresh cue at the start "
            "of each sentence so the first sentence's tone does not carry "
            "across the whole paragraph. Use at most one primary emotion per "
            "sentence and at most 3 cues per sentence. Cues are directions, "
            "not spoken words; never explain them. This is the one exception "
            "to the no-bracketed-markers rule: these cues are TTS directions, "
            "not emotion-state annotations."
        ),
        "Emotion cues: " + _bracketed(BASIC_EMOTIONS + ADVANCED_EMOTIONS),
        "Tone cues: " + _bracketed(TONE_TAGS),
        "Human sound cues: " + _bracketed(SOUND_TAGS),
        "Atmosphere and pause cues: " + _bracketed(SPECIAL_TAGS),
    ]
    if scoped:
        lines.append(
            "Scoped paired tags wrap only the affected words: "
            + ", ".join(f"<{tag}>...</{tag}>" for tag in SCOPED_TAGS)
            + "."
        )
    lines.append(
        "Any short natural-language direction in brackets also works, e.g. "
        "[tired, end of a long shift], and intensity modifiers such as "
        "[very excited] work."
    )
    return "\n".join(lines)


__all__ = [
    "ADVANCED_EMOTIONS",
    "ALL_BRACKET_TAGS",
    "BASIC_EMOTIONS",
    "SCOPED_MODEL_TIERS",
    "SCOPED_TAGS",
    "SOUND_TAGS",
    "SPECIAL_TAGS",
    "TONE_TAGS",
    "active_fish_voice_engine",
    "fish_voice_tags_block",
]
