"""Adapter contract for native speech delivery markup."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from core.voice_tags.canonical import CanonicalSpeech


@dataclass(frozen=True)
class VoiceTagContext:
    """The target engine context for one synthesis candidate."""

    engine_name: str = ""
    model: str | None = None
    voice: str | None = None
    language: str | None = None
    emotion: str | None = None


@dataclass(frozen=True)
class Translation:
    """Native text plus a record of what was applied or dropped."""

    text: str
    applied: tuple[str, ...] = ()
    dropped: tuple[str, ...] = ()
    #: Reserved for adapters whose native control is a request setting rather
    #: than inline text. The first-pass adapters leave this empty.
    request_options: Mapping[str, Any] = field(default_factory=dict)


class SpeechTagAdapter:
    """Translate canonical Fish Audio cues to one native dialect."""

    dialect: str = "plain"

    def supports_any_tags(self, ctx: VoiceTagContext) -> bool:
        """Whether this target has any native delivery tag to receive."""
        return False

    def supports_scoped(self, ctx: VoiceTagContext) -> bool:
        """Whether this target can map any canonical paired span."""
        return False

    def translate(self, speech: CanonicalSpeech, ctx: VoiceTagContext) -> Translation:
        raise NotImplementedError
