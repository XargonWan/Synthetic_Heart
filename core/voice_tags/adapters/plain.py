"""Plain text speech adapter: drop all delivery markup."""

from __future__ import annotations

from core.voice_tags.adapters.base import (
    SpeechTagAdapter,
    Translation,
    VoiceTagContext,
)
from core.voice_tags.canonical import CanonicalSpeech, collect_cue_names


class PlainTagAdapter(SpeechTagAdapter):
    dialect = "plain"

    def translate(self, speech: CanonicalSpeech, ctx: VoiceTagContext) -> Translation:
        return Translation(
            text=speech.plain_text(),
            dropped=collect_cue_names(speech.nodes),
        )


PLAIN_ADAPTER = PlainTagAdapter()
