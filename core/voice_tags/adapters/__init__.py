"""Speech-tag adapters available to Vox."""

from core.voice_tags.adapters.base import (
    SpeechTagAdapter,
    Translation,
    VoiceTagContext,
)
from core.voice_tags.adapters.fish import FISH_ADAPTER, FishTagAdapter
from core.voice_tags.adapters.kitten import (
    KITTEN_ADAPTER,
    KittenTagAdapter,
    is_kitten_tts2_model,
)
from core.voice_tags.adapters.plain import PLAIN_ADAPTER, PlainTagAdapter

__all__ = [
    "FISH_ADAPTER",
    "KITTEN_ADAPTER",
    "PLAIN_ADAPTER",
    "FishTagAdapter",
    "KittenTagAdapter",
    "PlainTagAdapter",
    "SpeechTagAdapter",
    "Translation",
    "VoiceTagContext",
    "is_kitten_tts2_model",
]
