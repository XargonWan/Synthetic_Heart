"""Fish Audio adapter: pass canonical cues through, filtering scoped spans."""

from __future__ import annotations

from core.voice_tags.adapters.base import (
    SpeechTagAdapter,
    Translation,
    VoiceTagContext,
)
from core.voice_tags.canonical import (
    SCOPED_MODEL_TIERS,
    CanonicalSpeech,
    collect_cue_names,
    render_fish,
    render_fish_scoped_whispers,
)


def _model_supports_scoped(model: str | None) -> bool:
    return str(model or "").strip().lower() in SCOPED_MODEL_TIERS


class FishTagAdapter(SpeechTagAdapter):
    dialect = "fish"

    def supports_any_tags(self, ctx: VoiceTagContext) -> bool:
        return True

    def supports_scoped(self, ctx: VoiceTagContext) -> bool:
        return _model_supports_scoped(ctx.model)

    def translate(self, speech: CanonicalSpeech, ctx: VoiceTagContext) -> Translation:
        preserve_scoped = self.supports_scoped(ctx)
        if preserve_scoped:
            text = render_fish_scoped_whispers(speech.nodes)
            dropped: tuple[str, ...] = ()
        else:
            text = render_fish(speech.nodes, preserve_scoped=False)
            dropped = tuple(
                name
                for name in collect_cue_names(speech.nodes)
                if name.startswith("<") and name.endswith(">")
            )
        return Translation(text=text, applied=("fish",), dropped=dropped)


FISH_ADAPTER = FishTagAdapter()
