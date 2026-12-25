# core/cortex_fallback.py
"""Staged cortex fallback chain: primary -> local -> cached/safe.

This module wraps the single chat-turn generation choke point with a fail-open,
three-stage degradation ladder so that an empty, failed or timed-out primary
generation never leaves the persona silent when a usable alternative exists:

    Stage 0 (primary)    — call the resolved engine; return on success.
    Stage 1 (fallbacks)  — if the primary returned empty/whitespace or raised
                           (including a provider ``APIStatusError`` or
                           ``TimeoutError``), try ``CORTEX_FALLBACK_ENGINE`` and
                           then each ``CORTEX_FALLBACK_ENGINES`` entry in order,
                           each under a shorter ``CORTEX_FALLBACK_TIMEOUT_SEC``
                           budget.
    Stage 2 (cached/safe)— if still no good text, replay a previously cached good
                           response for ``(engine_name, prompt_signature)`` when
                           ``CORTEX_CACHED_RESPONSE_ENABLED``; otherwise re-raise
                           the original exception / return empty so the terminal
                           fallback message in ``core.message_chain`` still applies.

Every helper is side-effect-free and catches all exceptions, degrading to a safe
default. Importing this module must never raise: config and logging access are
lazy and guarded. Engine selection is by registry name only — no keyword logic.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

try:
    from core.logging_utils import log_info, log_warning
except Exception:  # pragma: no cover - import must never raise

    def log_info(*_args: Any, **_kwargs: Any) -> None:
        pass

    def log_warning(*_args: Any, **_kwargs: Any) -> None:
        pass


# In-memory cache of good responses keyed by "engine:signature". Values are
# (expiry_monotonic, text). Best-effort only; a cache miss is never an error.
_response_cache: dict[str, tuple[float, str]] = {}
_CACHE_MAX_ENTRIES = 512


def _get_config_value(key: str, default: Any) -> Any:
    """Read a config value lazily, degrading to ``default`` on any failure."""
    try:
        from core.config_manager import config_registry

        return config_registry.get_value(key, default)
    except Exception:
        return default


def _to_bool(value: Any) -> bool:
    """Coerce a config value to bool, fail-safe."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "enabled")
    return bool(value)


def _is_good_text(text: Any) -> bool:
    """Return True when *text* is a non-empty, non-whitespace response."""
    if text is None:
        return False
    try:
        return bool(str(text).strip())
    except Exception:
        return False


def resolve_fallback_engine() -> str | None:
    """Return the configured fallback engine name, or ``None`` when disabled/empty."""
    try:
        name = str(_get_config_value("CORTEX_FALLBACK_ENGINE", "") or "").strip()
        return name or None
    except Exception:
        return None


def resolve_fallback_entries() -> list[tuple[str, str | None]]:
    """Return the ordered fallback chain as ``(engine, model)``.

    ``CORTEX_FALLBACK_ENGINE`` (the single key) keeps its first place with its own default
    model; ``CORTEX_FALLBACK_ENGINES`` (a JSON list edited in the WebUI, each item an engine
    or an engine with the model to run it with) follows. Duplicates and ``disabled`` are
    dropped. Never raises.
    """
    try:
        from core.config import parse_fallback_entries

        chain: list[tuple[str, str | None]] = []
        single = resolve_fallback_engine()
        if single:
            chain.append((single, None))
        taken = {name for name, _model in chain}
        for name, model in parse_fallback_entries(
            _get_config_value("CORTEX_FALLBACK_ENGINES", "[]")
        ):
            if name not in taken:
                taken.add(name)
                chain.append((name, model))
        return chain
    except Exception:
        return []


def resolve_fallback_engines() -> list[str]:
    """The engine names of :func:`resolve_fallback_entries`, in order."""
    return [name for name, _model in resolve_fallback_entries()]


def is_local_engine(name: str) -> bool:
    """Return True when *name* is listed in ``CORTEX_LOCAL_ENGINES`` (case-insensitive)."""
    try:
        raw = str(_get_config_value("CORTEX_LOCAL_ENGINES", "") or "")
        local = {token.strip().lower() for token in raw.split(",") if token.strip()}
        return str(name or "").strip().lower() in local
    except Exception:
        return False


def _fallback_enabled() -> bool:
    try:
        return _to_bool(_get_config_value("CORTEX_FALLBACK_ENABLED", True))
    except Exception:
        return True


def _cached_enabled() -> bool:
    try:
        return _to_bool(_get_config_value("CORTEX_CACHED_RESPONSE_ENABLED", True))
    except Exception:
        return True


def resolve_fallback_timeout() -> float:
    """Return ``CORTEX_FALLBACK_TIMEOUT_SEC`` clamped to [5, 600] seconds."""
    try:
        value = float(_get_config_value("CORTEX_FALLBACK_TIMEOUT_SEC", 60))
    except (TypeError, ValueError):
        value = 60.0
    return max(5.0, min(600.0, value))


def _cache_ttl() -> float:
    """Return ``CORTEX_CACHE_TTL_SEC`` clamped to [60, 86400] seconds."""
    try:
        value = float(_get_config_value("CORTEX_CACHE_TTL_SEC", 3600))
    except (TypeError, ValueError):
        value = 3600.0
    return max(60.0, min(86400.0, value))


def _prompt_key(
    engine_name: str, prompt_signature: str | None, interface_path: str | None = None
) -> str | None:
    """Build the cache key, or ``None`` to disable caching for this call.

    ``interface_path`` scopes the cache to the exact conversation/beat that
    produced it. Without this, two unrelated turns (e.g. a Grillo background
    beat and a real user chat) that happen to share the same ``engine_name``
    and an identical prompt *prefix* (``prompt_signature`` only hashes a
    bounded prefix — see ``_compute_prompt_signature`` in plugin_instance.py)
    would collide on the same key, and a "safe" cached response meant for one
    conversation could be replayed into a completely different one. See the
    incident this guards against: a Grillo diary-consolidation beat's cached
    reply was served to a user's unrelated chat message, which then tried
    to (and failed to) deliver itself back to the beat's internal pseudo
    interface instead of answering the user.
    """
    if not prompt_signature:
        return None
    return f"{str(engine_name)}:{str(interface_path or '')}:{str(prompt_signature)}"


def get_cached_response(prompt_key: str) -> str | None:
    """Return a live cached response for *prompt_key*, or ``None``. Never raises."""
    try:
        key = str(prompt_key)
        entry = _response_cache.get(key)
        if entry is None:
            return None
        expiry, text = entry
        if time.monotonic() >= expiry:
            _response_cache.pop(key, None)
            return None
        return text
    except Exception:
        return None


def set_cached_response(prompt_key: str, text: str) -> None:
    """Store a good response for *prompt_key* (best-effort, TTL + max-size). Never raises."""
    try:
        key = str(prompt_key)
        value = str(text)
        if not key or not value.strip():
            return
        _response_cache[key] = (time.monotonic() + _cache_ttl(), value)
        while len(_response_cache) > _CACHE_MAX_ENTRIES:
            try:
                oldest = min(_response_cache, key=lambda k: _response_cache[k][0])
                _response_cache.pop(oldest, None)
            except Exception:
                break
    except Exception:
        pass


async def _call_with_timeout(
    call_engine: Callable[..., Awaitable[Any]],
    engine_name: str,
    timeout: float,
    model: str | None = None,
) -> Any:
    """Call *call_engine* under a bounded ``asyncio.wait_for`` budget.

    ``model`` (the model chosen for a fallback entry) is passed as a second argument only
    when there is one, so a ``call_engine(name)`` that knows nothing of models still works.
    """
    pending = call_engine(engine_name, model) if model else call_engine(engine_name)
    return await asyncio.wait_for(pending, timeout=timeout)


async def run_cortex_with_fallback(
    *,
    engine_name: str,
    scope: str | None,
    call_engine: Callable[..., Awaitable[Any]],
    prompt_signature: str | None = None,
    interface_path: str | None = None,
) -> Any:
    """Run the staged cortex fallback chain and return the first good response.

    ``call_engine(name)`` must return an awaitable resolving to the generated
    text for ``name``. The primary engine is always attempted first and its
    result is returned untouched on success, so the primary path is
    indistinguishable from a direct call. Fail-open throughout: any failure in
    the fallback machinery degrades to the primary outcome (or empty).

    ``interface_path`` (the calling turn's ``example_chat/<chat_id>``,
    ``grillo/-1``, etc.) is folded into the Stage-2 cache key via
    ``_prompt_key`` so a cached response can only ever be replayed back to the
    same conversation/beat that produced it — never to an unrelated one.
    """
    # Stage 0 — primary engine.
    primary_text: Any = None
    primary_error: Exception | None = None
    try:
        primary_text = await call_engine(engine_name)
    except Exception as exc:
        primary_error = exc
        primary_text = None

    if _is_good_text(primary_text):
        key = _prompt_key(engine_name, prompt_signature, interface_path)
        if key is not None and _cached_enabled():
            set_cached_response(key, str(primary_text))
        return primary_text

    # Stage 1 — fallback engines, in order (empty/whitespace, timeout or any
    # other provider exception such as HTTP 402/401/5xx).
    if _fallback_enabled():
        for fallback_engine, fallback_model in resolve_fallback_entries():
            if fallback_engine == engine_name:
                continue
            try:
                fallback_text = await _call_with_timeout(
                    call_engine,
                    fallback_engine,
                    resolve_fallback_timeout(),
                    fallback_model,
                )
            except Exception as exc:
                log_warning(
                    f"[cortex_fallback] Fallback engine {fallback_engine!r} failed "
                    f"(scope={scope!r}): {exc}"
                )
                fallback_text = None
            if _is_good_text(fallback_text):
                log_info(
                    f"[cortex_fallback] Primary engine {engine_name!r} failed or "
                    f"produced no good text (scope={scope!r}); served by fallback "
                    f"engine {fallback_engine!r}"
                )
                key = _prompt_key(engine_name, prompt_signature, interface_path)
                if key is not None and _cached_enabled():
                    set_cached_response(key, str(fallback_text))
                return fallback_text

    # Stage 2 — cached/safe response.
    if _cached_enabled():
        key = _prompt_key(engine_name, prompt_signature, interface_path)
        if key is not None:
            cached = get_cached_response(key)
            if cached is not None:
                log_info(
                    f"[cortex_fallback] Primary engine {engine_name!r} and "
                    f"fallback produced no good text (scope={scope!r}); replaying "
                    f"a cached safe response"
                )
                return cached

    # No good text anywhere. Preserve the primary outcome so the terminal
    # fallback in core.message_chain still applies.
    if primary_error is not None:
        raise primary_error
    return primary_text
