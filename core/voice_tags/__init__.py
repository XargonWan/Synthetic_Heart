"""Canonical voice-delivery tags and per-engine adapters."""

from core.voice_tags.adapters import (
    FISH_ADAPTER,
    KITTEN_ADAPTER,
    PLAIN_ADAPTER,
    SpeechTagAdapter,
    Translation,
    VoiceTagContext,
)
from core.voice_tags.canonical import (
    ADVANCED_EMOTIONS,
    ALL_BRACKET_TAGS,
    BASIC_EMOTIONS,
    CanonicalSpeech,
    INTENSITY_MODIFIERS,
    SCOPED_MODEL_TIERS,
    SCOPED_TAGS,
    SOUND_TAGS,
    SPECIAL_TAGS,
    TONE_TAGS,
)
from core.voice_tags.prompt import VoiceTagTarget, voice_delivery_tags_block
from core.voice_tags.registry import (
    adapter_for_engine,
    engine_context,
    engine_dialect,
    get_adapter,
    translate_for_engine,
)

__all__ = [
    "ADVANCED_EMOTIONS",
    "ALL_BRACKET_TAGS",
    "BASIC_EMOTIONS",
    "CanonicalSpeech",
    "FISH_ADAPTER",
    "INTENSITY_MODIFIERS",
    "KITTEN_ADAPTER",
    "PLAIN_ADAPTER",
    "SCOPED_MODEL_TIERS",
    "SCOPED_TAGS",
    "SOUND_TAGS",
    "SPECIAL_TAGS",
    "SpeechTagAdapter",
    "TONE_TAGS",
    "Translation",
    "VoiceTagContext",
    "VoiceTagTarget",
    "adapter_for_engine",
    "engine_context",
    "engine_dialect",
    "get_adapter",
    "translate_for_engine",
    "voice_delivery_tags_block",
]
