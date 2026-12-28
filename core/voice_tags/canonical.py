"""Canonical Fish Audio voice-delivery markup.

The model writes this dialect inside spoken text. Vox adapters translate it
to the selected engine's native markup, or strip it for engines that take
plain text. This module owns the vocabulary, the parser and the plain
rendering; adapter behavior lives in ``core.voice_tags.adapters``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator, Union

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

#: Intensifiers accepted around an emotion cue. The canonical prompt publishes
#: these finite modifiers so adapters can recognize every cue it suggests.
INTENSITY_MODIFIERS: tuple[str, ...] = (
    "very",
    "extremely",
    "really",
    "deeply",
    "slightly",
    "a little",
    "a bit",
    "mildly",
    "somewhat",
    "quite",
)

ALL_BRACKET_TAGS: tuple[str, ...] = (
    BASIC_EMOTIONS + ADVANCED_EMOTIONS + TONE_TAGS + SOUND_TAGS + SPECIAL_TAGS
)

EMOTIONS: frozenset[str] = frozenset(BASIC_EMOTIONS + ADVANCED_EMOTIONS)
TONE_SET: frozenset[str] = frozenset(TONE_TAGS)
SOUND_SET: frozenset[str] = frozenset(SOUND_TAGS)
SPECIAL_SET: frozenset[str] = frozenset(SPECIAL_TAGS)
SCOPED_SET: frozenset[str] = frozenset(SCOPED_TAGS)


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Cue:
    raw: str
    name: str
    kind: str
    intensity: str | None = None


@dataclass(frozen=True)
class Span:
    tag: str
    raw_open: str
    raw_close: str
    children: tuple["Node", ...]


@dataclass(frozen=True)
class StrayTag:
    tag: str
    raw: str


Node = Union[Text, Cue, Span, StrayTag]


@dataclass(frozen=True)
class CanonicalSpeech:
    """Parsed canonical speech markup.

    ``raw`` is the cleaned spoken text exactly as received. ``nodes`` is the
    parsed tree used by adapters. Parsing happens once per message, before the
    candidate engine is chosen.
    """

    raw: str
    nodes: tuple[Node, ...]

    @classmethod
    def parse(cls, text: str) -> "CanonicalSpeech":
        raw = str(text or "")
        return cls(raw=raw, nodes=parse_nodes(raw))

    def plain_text(self) -> str:
        return render_plain(self.nodes)


_BRACKET_RE = re.compile(r"\[([^\[\]\r\n]{1,80})\]")
_SCOPED_RE = re.compile(
    r"<(/?)(whisper|emphasis|soft|fast|slow|stress|forceful)>", re.IGNORECASE
)
_TOKEN_RE = re.compile(
    r"\[([^\[\]\r\n]{1,80})\]|<(/?)(whisper|emphasis|soft|fast|slow|stress|forceful)>",
    re.IGNORECASE,
)
_INTENSITY_PREFIXES = tuple(sorted(INTENSITY_MODIFIERS, key=len, reverse=True))
_WHITESPACE_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.!?;:])")
_SQUARE_BRACKETS_RE = re.compile(r"[\[\]]")
_MAX_SPAN_DEPTH = 8


@dataclass(frozen=True)
class _Token:
    kind: str  # text | cue | open | close
    raw: str
    cue: Cue | None = None
    tag: str = ""


def _normalise(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value.strip().lower())


def _classify_bracket(content: str, raw: str) -> Cue | None:
    """Return a Cue for a bracket span, or None when it is literal text."""
    normalised = _normalise(content)
    if not normalised:
        return None
    if normalised in EMOTIONS:
        return Cue(raw=raw, name=normalised, kind="emotion")
    for modifier in _INTENSITY_PREFIXES:
        prefix = modifier + " "
        if normalised.startswith(prefix):
            base = normalised[len(prefix) :]
            if base in EMOTIONS:
                return Cue(
                    raw=raw,
                    name=base,
                    kind="emotion",
                    intensity=modifier,
                )
    if normalised in TONE_SET:
        return Cue(raw=raw, name=normalised, kind="tone")
    if normalised in SOUND_SET:
        return Cue(raw=raw, name=normalised, kind="sound")
    if normalised in SPECIAL_SET:
        return Cue(raw=raw, name=normalised, kind="special")
    # A short bracketed direction with letters is a cue attempt. Fish accepts
    # free-form tags; other targets drop it rather than speak the brackets.
    if any(ch.isalpha() for ch in normalised):
        return Cue(raw=raw, name=normalised, kind="unknown")
    return None


def _tokenize(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    last = 0
    for match in _TOKEN_RE.finditer(text):
        if match.start() > last:
            tokens.append(_Token(kind="text", raw=text[last : match.start()]))
        raw = match.group(0)
        if match.group(1) is not None:
            cue = _classify_bracket(match.group(1), raw)
            if cue is None:
                tokens.append(_Token(kind="text", raw=raw))
            else:
                tokens.append(_Token(kind="cue", raw=raw, cue=cue))
        else:
            slash = match.group(2)
            tag = match.group(3).lower()
            tokens.append(
                _Token(
                    kind="close" if slash else "open",
                    raw=raw,
                    tag=tag,
                )
            )
        last = match.end()
    if last < len(text):
        tokens.append(_Token(kind="text", raw=text[last:]))
    return tokens


def _parse_tokens(
    tokens: list[_Token],
    index: int,
    expected: str | None,
    depth: int,
) -> tuple[tuple[Node, ...], int, bool]:
    nodes: list[Node] = []
    i = index
    while i < len(tokens):
        token = tokens[i]
        if token.kind == "text":
            nodes.append(Text(token.raw))
            i += 1
        elif token.kind == "cue":
            if token.cue is not None:
                nodes.append(token.cue)
            i += 1
        elif token.kind == "close":
            if expected == token.tag:
                return tuple(nodes), i + 1, True
            nodes.append(StrayTag(tag=token.tag, raw=token.raw))
            i += 1
        elif token.kind == "open":
            if depth >= _MAX_SPAN_DEPTH:
                nodes.append(StrayTag(tag=token.tag, raw=token.raw))
                i += 1
                continue
            children, next_index, closed = _parse_tokens(
                tokens, i + 1, token.tag, depth + 1
            )
            if closed:
                nodes.append(
                    Span(
                        tag=token.tag,
                        raw_open=token.raw,
                        raw_close=tokens[next_index - 1].raw,
                        children=children,
                    )
                )
                i = next_index
            else:
                nodes.append(StrayTag(tag=token.tag, raw=token.raw))
                nodes.extend(children)
                i = next_index
        else:  # pragma: no cover - defensive
            i += 1
    return tuple(nodes), i, False


def parse_nodes(text: str) -> tuple[Node, ...]:
    tokens = _tokenize(text)
    nodes, _index, _closed = _parse_tokens(tokens, 0, None, 0)
    return nodes


def clean_plain_text(text: str) -> str:
    """Collapse whitespace and drop spaces left in front of punctuation."""
    cleaned = _WHITESPACE_RE.sub(" ", text).strip()
    return _SPACE_BEFORE_PUNCT_RE.sub(r"\1", cleaned)


def _strip_square_brackets(text: str) -> str:
    return _SQUARE_BRACKETS_RE.sub("", text)


def render_plain(nodes: tuple[Node, ...]) -> str:
    parts: list[str] = []

    def walk(items: tuple[Node, ...]) -> None:
        for node in items:
            if isinstance(node, Text):
                parts.append(_strip_square_brackets(node.text))
            elif isinstance(node, Span):
                walk(node.children)
            # Cues and stray scoped markers are directions, not spoken words.

    walk(nodes)
    return clean_plain_text("".join(parts))


def render_fish(nodes: tuple[Node, ...], *, preserve_scoped: bool) -> str:
    parts: list[str] = []

    def walk(items: tuple[Node, ...]) -> None:
        for node in items:
            if isinstance(node, Text):
                parts.append(node.text)
            elif isinstance(node, Cue):
                parts.append(node.raw)
            elif isinstance(node, Span):
                if preserve_scoped:
                    parts.append(node.raw_open)
                walk(node.children)
                if preserve_scoped:
                    parts.append(node.raw_close)
            elif isinstance(node, StrayTag):
                if preserve_scoped:
                    parts.append(node.raw)

    walk(nodes)
    return clean_plain_text("".join(parts))


_WHISPER_CUE_NAMES = frozenset({"whispering", "whisper"})


def render_fish_scoped_whispers(nodes: tuple[Node, ...]) -> str:
    """Render Fish S3/Drama markup with bracketed whispers made scoped.

    ``s3-pro``, ``s3-pro-free`` and ``drama-3`` keep a leading
    ``[whispering]`` active through later emotion and soft-tone cues. Express
    each bracketed whisper as ``<whisper>...</whisper>`` over the same span
    (until the next cue or end of the message) so the next cue restores
    normal delivery. All other markup is preserved as written.
    """
    parts: list[str] = []
    whisper_buf: list[str] | None = None

    def flush() -> None:
        nonlocal whisper_buf
        if whisper_buf is None:
            return
        inner = "".join(whisper_buf)
        whisper_buf = None
        core = inner.strip()
        if not core:
            parts.append(inner)
            return
        leading = inner[: len(inner) - len(inner.lstrip())]
        trailing = inner[len(inner.rstrip()) :]
        parts.extend((leading, "<whisper>", core, "</whisper>", trailing))

    def walk(items: tuple[Node, ...]) -> None:
        nonlocal whisper_buf
        for node in items:
            if isinstance(node, Text):
                if whisper_buf is not None:
                    whisper_buf.append(node.text)
                else:
                    parts.append(node.text)
            elif isinstance(node, Cue):
                if whisper_buf is not None:
                    flush()
                if node.name in _WHISPER_CUE_NAMES:
                    whisper_buf = []
                else:
                    parts.append(node.raw)
            elif isinstance(node, Span):
                if whisper_buf is not None:
                    flush()
                parts.append(node.raw_open)
                walk(node.children)
                if whisper_buf is not None:
                    flush()
                parts.append(node.raw_close)
            elif isinstance(node, StrayTag):
                if whisper_buf is not None:
                    flush()
                parts.append(node.raw)

    walk(nodes)
    flush()
    return clean_plain_text("".join(parts))


def iter_nodes(nodes: tuple[Node, ...]) -> Iterator[Node]:
    for node in nodes:
        yield node
        if isinstance(node, Span):
            yield from iter_nodes(node.children)


def collect_cue_names(nodes: tuple[Node, ...]) -> tuple[str, ...]:
    names: list[str] = []
    for node in iter_nodes(nodes):
        if isinstance(node, Cue):
            names.append(node.raw)
        elif isinstance(node, Span):
            names.append(f"<{node.tag}>")
        elif isinstance(node, StrayTag):
            names.append(node.raw)
    return tuple(names)


__all__ = [
    "ADVANCED_EMOTIONS",
    "ALL_BRACKET_TAGS",
    "BASIC_EMOTIONS",
    "CanonicalSpeech",
    "Cue",
    "EMOTIONS",
    "INTENSITY_MODIFIERS",
    "Node",
    "SCOPED_MODEL_TIERS",
    "SCOPED_TAGS",
    "SOUND_TAGS",
    "SPECIAL_TAGS",
    "Span",
    "StrayTag",
    "TONE_TAGS",
    "Text",
    "clean_plain_text",
    "collect_cue_names",
    "iter_nodes",
    "parse_nodes",
    "render_fish",
    "render_fish_scoped_whispers",
    "render_plain",
]
