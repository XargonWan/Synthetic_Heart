"""Canonical voice-delivery block for the main prompt."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

from core.voice_tags.canonical import (
    BASIC_EMOTIONS,
    ADVANCED_EMOTIONS,
    INTENSITY_MODIFIERS,
    SCOPED_TAGS,
    SOUND_TAGS,
    SPECIAL_TAGS,
    TONE_TAGS,
)
from core.voice_tags.registry import adapter_for_engine, engine_context


@dataclass(frozen=True)
class VoiceTagTarget:
    engine_name: str
    engine: Any
    model: str | None = None


def _parse_fallback_targets(raw: object) -> list[tuple[str, str | None]]:
    try:
        data: Any = json.loads(raw) if isinstance(raw, str) and raw.strip() else raw
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    entries: list[tuple[str, str | None]] = []
    seen: set[tuple[str, str | None]] = set()
    for item in data:
        if isinstance(item, dict):
            name = str(item.get("engine") or "").strip()
            model = str(item.get("model") or "").strip() or None
        else:
            name = str(item or "").strip()
            model = None
        if not name or name.lower() == "disabled":
            continue
        pair = (name, model)
        if pair not in seen:
            seen.add(pair)
            entries.append(pair)
    return entries


def _configured_voice_targets() -> list[VoiceTagTarget]:
    """Return loaded engines that may synthesize this reply.

    The active engine, configured fallback engines and engines named by
    language overrides are considered. Only already-loaded instances are
    inspected: prompt assembly must not import a heavy TTS engine.
    """
    try:
        from core.config_manager import config_registry
        from core.vox_registry import VOX_REGISTRY
    except Exception:
        return []

    active_name = ""
    fallbacks: list[tuple[str, str | None]] = []
    language_overrides: list[tuple[str, str | None]] = []
    try:
        active_name = str(
            config_registry.get_value(
                "ACTIVE_VOX_ENGINE",
                "",
                value_type=str,
                group="plugins",
                component="vox_plugin",
            )
            or ""
        ).strip()
    except Exception:
        active_name = ""
    try:
        raw_fallbacks = config_registry.get_value(
            "VOX_FALLBACK_ENGINES", "[]", value_type=str
        )
        fallbacks = _parse_fallback_targets(raw_fallbacks)
    except Exception:
        fallbacks = []
    try:
        raw_overrides = config_registry.get_value(
            "VOX_LANGUAGE_OVERRIDES", "{}", value_type=str
        )
        overrides = (
            json.loads(raw_overrides)
            if isinstance(raw_overrides, str)
            else raw_overrides
        )
        if isinstance(overrides, dict):
            for entry in overrides.values():
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("engine") or "").strip()
                model = str(entry.get("model") or "").strip() or None
                if name and name.lower() != "disabled":
                    language_overrides.append((name, model))
    except Exception:
        language_overrides = []

    targets: list[VoiceTagTarget] = []
    seen: set[tuple[str, str | None]] = set()
    ordered: list[tuple[str, str | None]] = []
    if active_name and active_name.lower() != "disabled":
        ordered.append((active_name, None))
    ordered.extend(fallbacks)
    ordered.extend(language_overrides)
    for name, model in ordered:
        key = (name, model)
        if key in seen:
            continue
        seen.add(key)
        try:
            instance = VOX_REGISTRY.get_instance(name)
        except Exception:
            instance = None
        if instance is not None:
            targets.append(VoiceTagTarget(name, instance, model))
    return targets


def _bracketed(tags: Iterable[str]) -> str:
    return " ".join(f"[{tag}]" for tag in tags)


def _build_block(*, include_scoped: bool) -> str:
    lines = [
        (
            "Voice delivery tags are active. The selected speech engine "
            "synthesises your message text, and these canonical Fish Audio "
            "delivery cues are translated into its native delivery controls. "
            "Write the cues inline in the message text as square-bracket tags "
            "placed before the sentence or phrase they apply to. Put a fresh "
            "cue at the start of each sentence so the first sentence's tone "
            "does not carry across the whole paragraph. Use at most one "
            "primary emotion per sentence and at most 3 cues per sentence. "
            "Cues are directions, not spoken words; never explain them. This "
            "is the one exception to the no-bracketed-markers rule: these "
            "cues are TTS directions, not emotion-state annotations."
        ),
        "Emotion cues: " + _bracketed(BASIC_EMOTIONS + ADVANCED_EMOTIONS),
        "Tone cues: " + _bracketed(TONE_TAGS),
        "Human sound cues: " + _bracketed(SOUND_TAGS),
        "Atmosphere and pause cues: " + _bracketed(SPECIAL_TAGS),
        (
            "Intensity modifiers may precede an emotion cue, for example "
            "[very happy], [slightly sad], [deeply moved]. Use only these "
            "modifiers: " + ", ".join(INTENSITY_MODIFIERS) + "."
        ),
    ]
    if include_scoped:
        lines.append(
            "Scoped paired tags wrap only the affected words: "
            + ", ".join(f"<{tag}>...</{tag}>" for tag in SCOPED_TAGS)
            + "."
        )
    return "\n".join(lines)


def voice_delivery_tags_block(
    targets: Iterable[VoiceTagTarget] | None = None,
) -> str:
    """Build the prompt block when some possible engine can use tags."""
    if targets is None:
        targets = _configured_voice_targets()
    capable = False
    scoped = False
    for target in targets:
        adapter = adapter_for_engine(target.engine)
        ctx = engine_context(
            target.engine,
            engine_name=target.engine_name,
            model=target.model,
        )
        if adapter.supports_any_tags(ctx):
            capable = True
        if adapter.supports_scoped(ctx):
            scoped = True
    if not capable:
        return ""
    return _build_block(include_scoped=scoped)


__all__ = [
    "VoiceTagTarget",
    "voice_delivery_tags_block",
]
