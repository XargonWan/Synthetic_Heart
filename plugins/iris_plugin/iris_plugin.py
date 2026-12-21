# plugins/iris_plugin.py
"""Iris — core vision plugin.

Routes all image/video analysis through the Iris engine registry (there is no
LLM-facing action since eda6ce84: ``vision_describe`` was removed from
``get_supported_actions``).  Interfaces and other plugins should call
``IrisPlugin.describe_media()`` instead of invoking engines directly.

Engines are registered by importing their modules; this plugin automatically
imports any built-in engines on startup.  Currently all shipping engines are
external-endpoint bridges — no local model is bundled.
"""

from __future__ import annotations

from core import stats_registry
import asyncio
import hashlib
import os
import time
from pathlib import Path
from typing import Any

from core.ai_plugin_base import AIPluginBase
from core.config import get_iris_fallback_entries_async
from core.config_manager import config_registry
from core.core_initializer import register_plugin
from core.iris_registry import IRIS_REGISTRY
from core.logging_utils import log_error, log_info, log_warning
from plugins.iris_base import IrisResult

# ---------------------------------------------------------------------------
# Durable media cache — Iris keeps a copy of analysed media so the synth can
# re-inspect it on later turns (the vision_describe action resolves a cached
# path recorded in chat-history metadata).  Managed centrally here, at the
# Iris subsystem level, so every interface shares the same behaviour.
# ---------------------------------------------------------------------------

_IRIS_CACHE_DIR = Path("tmp/iris_cache")
_IRIS_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days

# ---------------------------------------------------------------------------
# Config variables (hidden from Settings — Iris is configured via the Engines
# tab / external_endpoints, not the Settings page).
# ---------------------------------------------------------------------------

# Default instruction sent to the vision engine when no custom prompt is
# configured (IRIS_DEFAULT_PROMPT).  A neutral plain-text framing stops
# session-aware LLM backends from replying with structured/JSON output
# instead of a description.
_IRIS_DEFAULT_PROMPT_TEXT = (
    "IMPORTANT: Respond in plain conversational text only. "
    "Do NOT use JSON, XML or any structured format. "
    "Simply describe what you see in the image."
)


config_registry.get_value(
    "ACTIVE_IRIS_ENGINE",
    "disabled",
    value_type=str,
    group="plugins",
    component="iris_plugin",
    hidden=True,
)
config_registry.get_value(
    "IRIS_ENGINE_SETTINGS",
    "{}",
    value_type=str,
    group="plugins",
    component="iris_plugin",
    hidden=True,
)
config_registry.get_value(
    "IRIS_DEFAULT_PROMPT",
    _IRIS_DEFAULT_PROMPT_TEXT,
    value_type=str,
    group="plugins",
    component="iris_plugin",
    hidden=True,
)
config_registry.get_value(
    "IRIS_FALLBACK_ENGINES",
    "[]",
    value_type=str,
    group="plugins",
    component="iris_plugin",
    hidden=True,
    label="Iris fallback engines",
    description=(
        "Ordered JSON list of Iris engine names tried in turn when the active "
        "engine is unavailable or returns no description."
    ),
)
config_registry.get_value(
    "IRIS_DEFAULT_MODEL",
    "",
    value_type=str,
    group="plugins",
    component="iris_plugin",
    hidden=True,
)

# ---------------------------------------------------------------------------
# Plugin class
# ---------------------------------------------------------------------------


class IrisPlugin(AIPluginBase):
    """Core vision plugin.  Registers supported actions and delegates to engine."""

    display_name = "Iris (Vision)"

    # ------------------------------------------------------------------
    # Constructor
    # ------------------------------------------------------------------

    def __init__(self) -> None:
        super().__init__()
        self._active_engine_name: str = "disabled"
        self._engine_settings: dict[str, Any] = {}
        self._default_prompt: str = _IRIS_DEFAULT_PROMPT_TEXT
        self._default_model: str = ""

        # Import built-in engine modules so they self-register.
        # Currently empty — all engines arrive via external endpoints.
        self._import_builtin_engines()

        self.refresh_config()
        register_plugin("iris_plugin", self)
        from core.media_commands import register_media_command
        from core.iris_registry import IRIS_REGISTRY

        register_media_command(
            "iris", "Iris", "ACTIVE_IRIS_ENGINE", IRIS_REGISTRY, kind="vision"
        )
        log_info("[iris_plugin] Initialized.")

    # ------------------------------------------------------------------
    # Public API — used by interfaces and other plugins
    # ------------------------------------------------------------------

    async def describe_media(
        self,
        file_path: str,
        mime_type: str | None = None,
        prompt: str | None = None,
        engine_name: str | None = None,
        model: str | None = None,
    ) -> IrisResult | None:
        """Analyse an image or video file and return a textual description.

        Args:
            file_path:   Absolute or relative path to the media file.
            mime_type:   Optional MIME hint, e.g. ``"image/jpeg"``.
            prompt:      Optional instruction for the engine.  Falls back to
                         ``IRIS_DEFAULT_PROMPT`` when omitted.
            engine_name: Override the active engine for this call.

        Returns:
            :class:`IrisResult` with the description, or ``None`` when the
            engine is disabled or analysis fails.
        """
        self.refresh_config()

        if self._active_engine_name in ("disabled", "inline"):
            # 'inline' has no description engine — image bytes are forwarded to
            # the Cortex engine directly by the message chain instead.
            log_info(
                f"[iris_plugin] Engine '{self._active_engine_name}'; "
                "skipping vision analysis."
            )
            return None

        if not os.path.exists(file_path):
            log_error(f"[iris_plugin] File not found: {file_path}")
            return None

        effective_prompt = prompt or self._default_prompt
        effective_model = model if model is not None else self._default_model or None
        name = engine_name or self._active_engine_name

        result = await self._describe_with(
            name, file_path, mime_type, effective_prompt, effective_model
        )
        if result is None and engine_name is None:
            # The active engine is unavailable or gave nothing usable: walk the
            # configured fallback engines in order. Each runs with the model chosen
            # for it in the list (its own default when none), never the active
            # engine's model pin.
            for (
                fallback_name,
                fallback_model,
            ) in await get_iris_fallback_entries_async():
                if fallback_name == name:
                    continue
                log_warning(
                    f"[iris_plugin] Engine '{name}' failed; trying fallback "
                    f"engine '{fallback_name}'."
                )
                result = await self._describe_with(
                    fallback_name,
                    file_path,
                    mime_type,
                    effective_prompt,
                    fallback_model,
                )
                if result is not None:
                    name = fallback_name
                    break
        if result is None:
            return None

        log_info(
            f"[iris_plugin] Vision analysis via '{name}': "
            f"{result.description[:80]!r} (lang={result.language!r})"
        )
        return result

    async def _describe_with(
        self,
        name: str,
        file_path: str,
        mime_type: str | None,
        prompt: str,
        model: str | None,
    ) -> IrisResult | None:
        """:meth:`_describe_raw`, timed per engine for the Stats page (``None`` counts as a failure)."""
        with stats_registry.track_engine("iris", name) as call:
            outcome = await self._describe_raw(
                name, file_path, mime_type, prompt, model
            )
            if outcome is None:
                call.fail()
            return outcome

    async def _describe_raw(
        self,
        name: str,
        file_path: str,
        mime_type: str | None,
        prompt: str,
        model: str | None,
    ) -> IrisResult | None:
        """Run one engine; ``None`` when it cannot be loaded or gives no usable text."""
        try:
            engine = IRIS_REGISTRY.load_engine(name)
        except Exception as exc:
            log_error(f"[iris_plugin] Cannot load engine '{name}': {exc}")
            return None

        try:
            kwargs: dict[str, str] = {}
            if model is not None:
                kwargs["model"] = model

            if asyncio.iscoroutinefunction(engine.describe_image):
                result: IrisResult | None = await engine.describe_image(
                    file_path, mime_type, prompt, **kwargs
                )
            else:
                result = await asyncio.to_thread(
                    engine.describe_image, file_path, mime_type, prompt, **kwargs
                )

            if result is None:
                return None

            # Sanity-check: reject responses that look like JSON action payloads
            # (e.g. {"actions": [...]}).  This happens when the vision engine is
            # backed by a session-aware LLM (Gemini Web via zen) that
            # responds in the trained SyntH action schema instead of describing
            # the image in plain text.
            desc = result.description.strip() if result.description else ""
            if desc.startswith("{"):
                try:
                    import json as _json

                    _parsed = _json.loads(desc)
                    if isinstance(_parsed, dict) and "actions" in _parsed:
                        log_warning(
                            f"[iris_plugin] Engine '{name}' returned JSON actions instead of "
                            "a vision description — discarding invalid response"
                        )
                        return None
                except (ValueError, TypeError):
                    pass  # Not valid JSON — keep the response as-is

            return result
        except Exception as exc:
            log_error(f"[iris_plugin] Vision analysis error ({name}): {exc}")
            return None

    # ------------------------------------------------------------------
    # Durable media cache
    # ------------------------------------------------------------------

    @classmethod
    def cache_media_bytes(
        cls,
        media_bytes: bytes,
        mime_type: str | None = None,
    ) -> str | None:
        """Persist media bytes into the Iris cache and return the file path.

        The path is content-addressed (SHA-256 of the bytes), so re-caching the
        same media reuses the existing file.  Stale entries are pruned lazily on
        every call.  Returns ``None`` when *media_bytes* is empty or the write
        fails.
        """
        if not media_bytes:
            return None
        try:
            cls._prune_cache()
            _IRIS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(media_bytes).hexdigest()
            suffix = cls._mime_suffix(mime_type)
            target = _IRIS_CACHE_DIR / f"{digest}{suffix}"
            if not target.exists():
                target.write_bytes(media_bytes)
            else:
                # Refresh mtime so the TTL sweep keeps recently-used media.
                os.utime(target, None)
            return str(target.resolve())
        except Exception as exc:
            log_warning(f"[iris_plugin] Failed to cache media: {exc}")
            return None

    @staticmethod
    def _prune_cache() -> None:
        """Remove cached media files older than the configured TTL."""
        try:
            if not _IRIS_CACHE_DIR.exists():
                return
            cutoff = time.time() - _IRIS_CACHE_TTL_SECONDS
            for entry in _IRIS_CACHE_DIR.iterdir():
                try:
                    if entry.is_file() and entry.stat().st_mtime < cutoff:
                        entry.unlink()
                except OSError:
                    continue
        except Exception as exc:
            log_warning(f"[iris_plugin] Cache prune skipped: {exc}")

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------

    def refresh_config(self) -> None:
        """Re-read exposed variables (allows WebUI hot-changes)."""
        try:
            self._active_engine_name = str(
                config_registry.get_value(
                    "ACTIVE_IRIS_ENGINE",
                    "disabled",
                    value_type=str,
                    group="plugins",
                    component="iris_plugin",
                )
            )

            import json

            raw_settings = config_registry.get_value(
                "IRIS_ENGINE_SETTINGS",
                "{}",
                value_type=str,
                group="plugins",
                component="iris_plugin",
            )
            try:
                self._engine_settings = json.loads(raw_settings or "{}")
            except Exception:
                self._engine_settings = {}

            self._default_prompt = str(
                config_registry.get_value(
                    "IRIS_DEFAULT_PROMPT",
                    _IRIS_DEFAULT_PROMPT_TEXT,
                    value_type=str,
                    group="plugins",
                    component="iris_plugin",
                )
            )
            self._default_model = str(
                config_registry.get_value(
                    "IRIS_DEFAULT_MODEL",
                    "",
                    value_type=str,
                    group="plugins",
                    component="iris_plugin",
                )
            )
        except Exception as exc:
            log_warning(f"[iris_plugin] refresh_config failed: {exc}")

    # ------------------------------------------------------------------
    # Vision helpers
    # ------------------------------------------------------------------
    # The media-resolution helpers of the removed ``vision_describe`` action
    # (_resolve_media_target, _resolve_cached_media, _materialize_*_media) were
    # deleted in c1940581; ``git show c1940581`` brings them back.

    @staticmethod
    def _mime_suffix(mime_type: str | None) -> str:
        if not mime_type or "/" not in mime_type:
            return ""
        return f".{mime_type.split('/', 1)[1].split(';', 1)[0]}"

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _import_builtin_engines() -> None:
        """Import built-in Iris engine modules so they self-register.

        Currently empty — all engines are registered via external endpoints.
        Local vision models may be added here in the future.
        """
        builtins: list[str] = []
        for mod in builtins:
            try:
                __import__(mod)
            except Exception as exc:
                log_warning(
                    f"[iris_plugin] Could not import engine module '{mod}': {exc}"
                )


# ---------------------------------------------------------------------------
# Module-level sentinel (referenced by core_initializer / other plugins)
# ---------------------------------------------------------------------------

PLUGIN_CLASS = IrisPlugin
