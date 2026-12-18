# core/media_dispatcher.py
"""Central dispatcher for incoming media files from any interface.

Interfaces (Matrix, WebUI …) receive media files from
their respective protocols.  **They must not attempt to understand the media
themselves** — they hand the file off here and receive a plain string that
they can enqueue into the message chain.

Escalation order
----------------
1. **Auris** (file-based STT) — primary path for audio/*  mime types.
   Delegates to whatever ``ACTIVE_AURIS_ENGINE`` is configured.

2. **Iris** (vision) — primary path for image/* and video/* mime types.
   Delegates to whatever ``ACTIVE_IRIS_ENGINE`` is configured.

3. **Live engine fallback** — invoked when Auris/Iris is unavailable or
   returns ``None``.  Uses ``live_registry.find_engine_by_capabilities`` to
   locate the first registered engine that exposes ``transcribe_file()``.

4. **``None``** — all engines failed or were unavailable.  The caller is
   responsible for providing a sensible placeholder text so the LLM receives
   at minimum a context hint (e.g. ``"[User sent a media message]"``).

Files that no engine reads (documents, spreadsheets, archives, other formats)
----------------------------------------------------------------------------
Do **not** add a branch for them here, and do not import or name the plugin that
reads them: that reader is an *extension*, it may be absent, and the Core must
keep working without it.  How such a file gets read is decided by who has to decide
that an action is needed (design: ``docs/plugin_platform/media_intake_design.rst``):

* the **Core** decides, from the file's MIME type alone: an extension declares in
  its manifest that it turns that type into text (``[[provides.intake]]``, *not
  implemented yet*) and the Core calls its action before the turn, the way Iris
  describes an image.  Never decide from the words of the message;
* the **model** decides, in chat: the action declares a ``scope`` that the chat
  catalog carries and typed, described fields (a plugin that mixes two songs is
  this case: it needs the person's intent, not a file type);
* the **agent** decides, with a loop: several dependent steps, or no extension
  for the file.  This is also what happens today, through
  ``core/attachment_notice.py`` and ``agent_needed``, and it is the fallback of
  the other two.

An agent adding a plugin that handles files should follow that document rather
than adding a special case to this module or to ``core/plugin_instance.py``.

Usage
-----
::

    from core.media_dispatcher import dispatch_media

    text = await dispatch_media(file_path, mime_type)
    text = text or "[User sent a media message]"

This module is **import-safe** from all interfaces and plugins — it only does
lazy imports of registries and plugins to avoid circular dependencies.
"""

from __future__ import annotations

from core.logging_utils import log_debug, log_info, log_warning


async def dispatch_media(
    file_path: str,
    mime_type: str | None,
    *,
    context_hint: str | None = None,
) -> str | None:
    """Attempt to extract a text representation from *file_path*.

    Args:
        file_path:    Absolute path to the downloaded media file.
        mime_type:    MIME type hint (e.g. ``"audio/ogg"``, ``"video/mp4"``).
                      Used to decide which engine to try first.
        context_hint: Optional free-text hint for logging (e.g. ``"voice_note"``).

    Returns:
        Transcribed / described text, or ``None`` if all engines failed.
    """
    log_debug(
        f"[media_dispatcher] dispatch_media called: mime={mime_type!r}"
        + (f" hint={context_hint!r}" if context_hint else "")
    )

    # ------------------------------------------------------------------
    # Step 1 — Auris STT (primary path, audio/* only)
    # ------------------------------------------------------------------
    if mime_type and mime_type.startswith("audio"):
        if _is_subsystem_inline("auris_plugin", "ACTIVE_AURIS_ENGINE"):
            log_debug(
                "[media_dispatcher] Auris inline mode: skipping transcription so "
                "raw audio is forwarded to the LLM."
            )
            return None
        result = await _try_auris(file_path, mime_type)
        if result:
            log_info(
                f"[media_dispatcher] Auris transcription success ({len(result)} chars)."
            )
            return result
        log_debug("[media_dispatcher] Auris returned no transcription; escalating.")

    # ------------------------------------------------------------------
    # Step 2 — Iris vision (image/* and video/*)
    # ------------------------------------------------------------------
    if mime_type and mime_type.startswith(("image/", "video/")):
        if _is_subsystem_inline("iris_plugin", "ACTIVE_IRIS_ENGINE"):
            log_debug(
                "[media_dispatcher] Iris inline mode: skipping description so "
                "raw media is forwarded to the LLM."
            )
            return None
        result = await _try_iris(file_path, mime_type)
        if result:
            log_info(
                f"[media_dispatcher] Iris vision description success ({len(result)} chars)."
            )
            return result
        log_debug("[media_dispatcher] Iris returned no description; escalating.")

    # ------------------------------------------------------------------
    # Step 3 — Live engine fallback (transcribe_file)
    # ------------------------------------------------------------------
    result = await _try_live_fallback(file_path, mime_type)
    if result:
        log_info(
            f"[media_dispatcher] Live fallback transcription success ({len(result)} chars)."
        )
        return result
    log_warning(
        "[media_dispatcher] All engines returned no transcription. "
        "Caller should enqueue a placeholder text."
    )
    return None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _is_subsystem_inline(plugin_key: str, config_key: str) -> bool:
    """Return ``True`` when the given input subsystem is set to ``"inline"``.

    In ``inline`` mode the subsystem (Auris STT / Iris vision) is bypassed and
    the raw media bytes are forwarded to the Cortex engine, so the dispatcher
    must not transcribe/describe — including via the Live fallback.  Best-effort:
    reads the live plugin instance first, then the config registry.
    """
    try:
        from core.core_initializer import PLUGIN_REGISTRY

        plug = PLUGIN_REGISTRY.get(plugin_key)
        if plug is not None:
            try:
                plug.refresh_config()
            except Exception:
                pass
            return str(getattr(plug, "_active_engine_name", "")) == "inline"
    except Exception:
        pass
    try:
        from core.config_manager import config_registry

        return (
            str(config_registry.get_value(config_key, "", value_type=str)) == "inline"
        )
    except Exception:
        return False


async def _try_auris(file_path: str, mime_type: str | None) -> str | None:
    """Try the configured Auris STT engine."""
    try:
        from core.core_initializer import PLUGIN_REGISTRY  # type: ignore[import]

        auris = PLUGIN_REGISTRY.get("auris_plugin")
        if auris is None:
            log_debug("[media_dispatcher] Auris plugin not loaded.")
            return None

        result = await auris.transcribe_audio(file_path, mime_type)
        return result.text if result else None
    except Exception as exc:
        log_warning(f"[media_dispatcher] Auris error: {exc}")
        return None


async def _try_iris(file_path: str, mime_type: str | None) -> str | None:
    """Try the configured Iris vision engine."""
    try:
        from core.core_initializer import PLUGIN_REGISTRY

        iris = PLUGIN_REGISTRY.get("iris_plugin")
        if iris is None:
            log_debug("[media_dispatcher] Iris plugin not loaded.")
            return None

        result = await iris.describe_media(file_path, mime_type)
        return result.description if result else None
    except Exception as exc:
        log_warning(f"[media_dispatcher] Iris error: {exc}")
        return None


async def _try_live_fallback(file_path: str, mime_type: str | None) -> str | None:
    """Try the first Live engine that supports file-based transcription."""
    try:
        from core.live_registry import LIVE_REGISTRY  # type: ignore[import]

        # Prefer engines that explicitly flag input capability.
        engine_name = LIVE_REGISTRY.find_engine_by_capabilities({"input": True})
        if engine_name is None:
            log_debug("[media_dispatcher] No Live engine with input capability found.")
            return None

        engine = LIVE_REGISTRY.load_engine(engine_name)
        transcribe_file = getattr(engine, "transcribe_file", None)
        if not callable(transcribe_file):
            log_debug(
                f"[media_dispatcher] Live engine '{engine_name}' has no transcribe_file()."
            )
            return None

        log_info(
            f"[media_dispatcher] Using Live engine '{engine_name}' as fallback for "
            f"mime={mime_type!r}."
        )
        result: str | None = await transcribe_file(file_path, mime_type)
        return result or None
    except Exception as exc:
        log_warning(f"[media_dispatcher] Live fallback error: {exc}")
        return None
