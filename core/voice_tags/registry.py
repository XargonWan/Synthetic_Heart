"""Resolve and run the native speech-tag adapter for a Vox engine."""

from __future__ import annotations

from typing import Any

from core.logging_utils import log_debug, log_warning
from core.voice_tags.adapters import (
    FISH_ADAPTER,
    KITTEN_ADAPTER,
    PLAIN_ADAPTER,
    SpeechTagAdapter,
    Translation,
    VoiceTagContext,
)
from core.voice_tags.canonical import CanonicalSpeech

_ADAPTERS: dict[str, SpeechTagAdapter] = {
    "fish": FISH_ADAPTER,
    "kitten": KITTEN_ADAPTER,
    "plain": PLAIN_ADAPTER,
}
_WARNED_DIALECTS: set[str] = set()


def get_adapter(dialect: str | None) -> SpeechTagAdapter:
    """Return the adapter for *dialect*, falling back safely to plain text."""
    key = str(dialect or "plain").strip().lower() or "plain"
    adapter = _ADAPTERS.get(key)
    if adapter is not None:
        return adapter
    if key not in _WARNED_DIALECTS:
        _WARNED_DIALECTS.add(key)
        log_warning(
            f"[voice_tags] unknown speech-tag dialect '{key}': using plain text"
        )
    return PLAIN_ADAPTER


def engine_dialect(engine: Any) -> str | None:
    """Ask an engine for its native inline speech-tag dialect."""
    reader = getattr(engine, "voice_tag_dialect", None)
    if not callable(reader):
        return None
    try:
        value = reader()
    except Exception as exc:
        log_warning(f"[voice_tags] voice_tag_dialect failed: {exc}")
        return None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def engine_context(
    engine: Any,
    *,
    engine_name: str = "",
    model: str | None = None,
    voice: str | None = None,
    language: str | None = None,
    emotion: str | None = None,
) -> VoiceTagContext:
    """Build adapter context, resolving the model actually used for the call."""
    actual_model = str(model).strip() if model else ""
    if not actual_model:
        reader = getattr(engine, "active_model_id", None)
        if callable(reader):
            try:
                actual_model = str(reader() or "").strip()
            except Exception:
                actual_model = ""
    return VoiceTagContext(
        engine_name=str(engine_name or ""),
        model=actual_model or None,
        voice=str(voice).strip() if voice else None,
        language=str(language).strip() if language else None,
        emotion=str(emotion).strip() if emotion else None,
    )


def adapter_for_engine(engine: Any) -> SpeechTagAdapter:
    return get_adapter(engine_dialect(engine))


def translate_for_engine(
    engine: Any,
    speech: CanonicalSpeech | str,
    *,
    engine_name: str = "",
    model: str | None = None,
    voice: str | None = None,
    language: str | None = None,
    emotion: str | None = None,
) -> Translation:
    """Translate canonical speech for *engine* and the model actually used."""
    if isinstance(speech, str):
        speech = CanonicalSpeech.parse(speech)
    adapter = adapter_for_engine(engine)
    ctx = engine_context(
        engine,
        engine_name=engine_name,
        model=model,
        voice=voice,
        language=language,
        emotion=emotion,
    )
    try:
        translation = adapter.translate(speech, ctx)
    except Exception as exc:
        log_warning(
            f"[voice_tags] adapter '{adapter.dialect}' failed: {exc}; using plain text"
        )
        translation = PLAIN_ADAPTER.translate(speech, ctx)
    try:
        log_debug(
            f"[voice_tags] {engine_name or adapter.dialect}: dialect={adapter.dialect} "
            f"model={ctx.model or '-'} applied={len(translation.applied)} "
            f"dropped={len(translation.dropped)}"
        )
    except Exception:
        pass
    return translation


__all__ = [
    "adapter_for_engine",
    "engine_context",
    "engine_dialect",
    "get_adapter",
    "translate_for_engine",
]
