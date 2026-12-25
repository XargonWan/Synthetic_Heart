"""Kitten TTS 2 adapter.

Kitten TTS 2 accepts one leading ``[emotion]`` from ten values, inline
``<sound>`` events from ten values, and ``(((emphasis)))`` spans of at most 80
characters. Mini, Nano, Pico and KittenTTS 0.8 accept none of them, so those
models fall back to plain text.

The emotion map is a draft partition of the 49 canonical Fish emotions into
Kitten's ten recognition values. Kitten calls emotion steering experimental; the
adapter guarantees native markup is emitted, not a guaranteed performance.
"""

from __future__ import annotations

import re
from typing import Iterator

from core.voice_tags.adapters.base import (
    SpeechTagAdapter,
    Translation,
    VoiceTagContext,
)
from core.voice_tags.adapters.plain import PLAIN_ADAPTER
from core.voice_tags.canonical import (
    CanonicalSpeech,
    Cue,
    Node,
    Span,
    StrayTag,
    Text,
    clean_plain_text,
)

_KITTEN_TTS2_MODELS = frozenset(
    {
        "kitten-tts-2",
        "kitten-tts-2-latest",
        "kittentts2",
        "kittentts-2",
        "kittentts2-latest",
    }
)

_EMOTION_GROUPS: dict[str, tuple[str, ...]] = {
    "joyful": (
        "happy",
        "satisfied",
        "delighted",
        "proud",
        "hopeful",
        "optimistic",
    ),
    "sad": (
        "sad",
        "upset",
        "depressed",
        "unhappy",
        "disappointed",
        "regretful",
        "guilty",
        "pessimistic",
        "lonely",
    ),
    "angry": (
        "angry",
        "frustrated",
        "disgusted",
        "jealous",
        "envious",
    ),
    "excited": (
        "excited",
        "hysterical",
    ),
    "nervous": (
        "nervous",
        "scared",
        "worried",
        "embarrassed",
        "anxious",
        "uncertain",
        "ashamed",
    ),
    "contemplative": (
        "calm",
        "relaxed",
        "curious",
        "doubtful",
        "confused",
    ),
    "stern": (
        "confident",
        "sarcastic",
        "disdainful",
        "contemptuous",
        "determined",
    ),
    "surprised": ("surprised",),
    "tender": (
        "empathetic",
        "moved",
        "grateful",
        "nostalgic",
        "sympathetic",
        "compassionate",
    ),
    "mundane": (
        "indifferent",
        "bored",
        "resigned",
    ),
}

KITTEN_EMOTION_MAP: dict[str, str] = {
    fish_emotion: kitten_emotion
    for kitten_emotion, fish_emotions in _EMOTION_GROUPS.items()
    for fish_emotion in fish_emotions
}

_KITTEN_SOUND_MAP: dict[str, str] = {
    "laughing": "laugh",
    "chuckling": "giggle",
    "sobbing": "sob",
    "crying loudly": "sob",
    "sighing": "sigh",
    "gasping": "gasp",
}

_KITTEN_PAUSE_MAP: dict[str, str] = {
    "break": "pause",
    "long-break": "pause",
}

_SENTENCE_END_RE = re.compile(r"[.!?。！？](?=\s|$)")
_SQUARE_BRACKETS_RE = re.compile(r"[\[\]]")
_EMPHASIS_FORBIDDEN_RE = re.compile(r"[()\r\n]")


def is_kitten_tts2_model(model: str | None) -> bool:
    """Return True only for the full Kitten TTS 2 tag-capable model."""
    normalised = str(model or "").strip().lower().replace("_", "-")
    return normalised in _KITTEN_TTS2_MODELS


def _strip_brackets(text: str) -> str:
    return _SQUARE_BRACKETS_RE.sub("", text)


def _emphasis_content(children: tuple[Node, ...]) -> str | None:
    if not children:
        return None
    pieces: list[str] = []
    for child in children:
        if not isinstance(child, Text):
            return None
        pieces.append(child.text)
    content = "".join(pieces).strip()
    if not content:
        return None
    if len(content) > 80 or _EMPHASIS_FORBIDDEN_RE.search(content):
        return None
    return content


def _iter_events(nodes: tuple[Node, ...]) -> Iterator[tuple[str, object]]:
    for node in nodes:
        if isinstance(node, Text):
            yield ("text", _strip_brackets(node.text))
        elif isinstance(node, Cue):
            yield ("cue", node)
        elif isinstance(node, StrayTag):
            continue
        elif isinstance(node, Span):
            if node.tag in {"emphasis", "stress"}:
                content = _emphasis_content(node.children)
                if content is not None:
                    yield ("atom", f"((({content})))")
                    continue
            yield from _iter_events(node.children)


class KittenTagAdapter(SpeechTagAdapter):
    dialect = "kitten"

    def supports_any_tags(self, ctx: VoiceTagContext) -> bool:
        return is_kitten_tts2_model(ctx.model)

    def supports_scoped(self, ctx: VoiceTagContext) -> bool:
        return self.supports_any_tags(ctx)

    def translate(self, speech: CanonicalSpeech, ctx: VoiceTagContext) -> Translation:
        if not self.supports_any_tags(ctx):
            return PLAIN_ADAPTER.translate(speech, ctx)

        sentences: list[tuple[str | None, str]] = []
        parts: list[str] = []
        current_emotion: list[str | None] = [None]
        applied: list[str] = []
        dropped: list[str] = []

        def flush() -> None:
            content = clean_plain_text("".join(parts))
            if content:
                sentences.append((current_emotion[0], content))
            parts.clear()
            current_emotion[0] = None

        def feed_text(text: str) -> None:
            start = 0
            for match in _SENTENCE_END_RE.finditer(text):
                parts.append(text[start : match.end()])
                flush()
                start = match.end()
            if start < len(text):
                parts.append(text[start:])

        for kind, payload in _iter_events(speech.nodes):
            if kind == "text":
                feed_text(str(payload))
            elif kind == "atom":
                parts.append(str(payload))
            elif kind == "cue":
                cue = payload
                assert isinstance(cue, Cue)
                if cue.kind == "emotion":
                    mapped = KITTEN_EMOTION_MAP.get(cue.name)
                    if mapped and current_emotion[0] is None:
                        current_emotion[0] = mapped
                        applied.append(f"[{mapped}]")
                    else:
                        dropped.append(cue.raw)
                elif cue.kind == "sound":
                    native = _KITTEN_SOUND_MAP.get(cue.name)
                    if native:
                        parts.append(f"<{native}>")
                        applied.append(f"<{native}>")
                    else:
                        dropped.append(cue.raw)
                elif cue.kind == "special":
                    native = _KITTEN_PAUSE_MAP.get(cue.name)
                    if native:
                        parts.append(f"<{native}>")
                        applied.append(f"<{native}>")
                    else:
                        dropped.append(cue.raw)
                else:
                    dropped.append(cue.raw)

        flush()
        rendered = " ".join(
            f"[{emotion}] {content}" if emotion else content
            for emotion, content in sentences
        )
        return Translation(
            text=clean_plain_text(rendered),
            applied=tuple(applied),
            dropped=tuple(dropped),
        )


KITTEN_ADAPTER = KittenTagAdapter()
