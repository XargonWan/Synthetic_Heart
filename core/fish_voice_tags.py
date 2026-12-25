"""Compatibility facade for the canonical voice-delivery vocabulary.

The canonical vocabulary and prompt block now live in ``core.voice_tags``.
This module keeps the old imports working.
"""

from __future__ import annotations

from typing import Any

from core.voice_tags.canonical import (
    ADVANCED_EMOTIONS,
    ALL_BRACKET_TAGS,
    BASIC_EMOTIONS,
    INTENSITY_MODIFIERS,
    SCOPED_MODEL_TIERS,
    SCOPED_TAGS,
    SOUND_TAGS,
    SPECIAL_TAGS,
    TONE_TAGS,
)
from core.voice_tags.prompt import VoiceTagTarget, voice_delivery_tags_block


def fish_voice_tags_block(engine: Any | None = None) -> str:
    """Return the voice-delivery block, optionally for a specific engine."""
    targets = None
    if engine is not None:
        targets = [VoiceTagTarget("", engine)]
    return voice_delivery_tags_block(targets)


__all__ = [
    "ADVANCED_EMOTIONS",
    "ALL_BRACKET_TAGS",
    "BASIC_EMOTIONS",
    "INTENSITY_MODIFIERS",
    "SCOPED_MODEL_TIERS",
    "SCOPED_TAGS",
    "SOUND_TAGS",
    "SPECIAL_TAGS",
    "TONE_TAGS",
    "fish_voice_tags_block",
]
