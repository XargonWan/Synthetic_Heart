# core/cortex_api_logger.py
"""Human-readable logger for cortex LLM API requests and responses.

Writes a dedicated log file (``logs/cortex_api.log``) that records every
request/response cycle for any cortex engine.  The format is designed to
be easy to read when tailing or opening in an editor:

    ═══ REQUEST  [2026-03-03 14:05:12] engine=openrouter model=x-ai/grok-4.1-fast ═══
    ... payload ...
    ─── RESPONSE [2026-03-03 14:05:14] status=200 tokens=483 ────────────────────────
    ... response body ...

Usage from any cortex engine::

    from core.cortex_api_logger import log_cortex_request, log_cortex_response

    log_cortex_request("openrouter", model=model, payload=payload)
    # ... perform HTTP call ...
    log_cortex_response("openrouter", model=model, status=200, body=data, usage=usage)
"""

from __future__ import annotations

import json
import logging
import os
import textwrap
import contextvars
import threading
import time
from importlib import import_module
from datetime import datetime, timezone
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

_DEFAULT_LOG_DIR = os.path.join(os.getcwd(), "logs")
_LOG_DIR = os.getenv("LOG_DIR", _DEFAULT_LOG_DIR)
_LOG_FILE = os.path.join(_LOG_DIR, "cortex_api.log")

_logger: logging.Logger | None = None
_runtime_logger: logging.Logger | None = None
_langfuse_client: Any | None = None
# Default is an immutable tuple: a mutable default list would be shared across
# all contexts that never call set() (call sites copy via list(...get())).
_langfuse_ctx: contextvars.ContextVar[Sequence[dict[str, Any]]] = (
    contextvars.ContextVar("cortex_api_langfuse_ctx", default=())
)
# Per-turn attribution context (interface, user, session, mode) bound by the
# engine bridge so every log_cortex_request/response pair — including retries
# and nested calls such as TTS — is attributed to the same conversation.
_langfuse_turn_ctx: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "cortex_api_langfuse_turn_ctx", default={}
)
_langfuse_warning_keys: set[str] = set()
_langfuse_sdk_handler_marker = "_synth_langfuse_sdk_handler"

# Separator widths
_WIDTH = 90


def _get_logger() -> logging.Logger:
    """Lazily initialise and return the cortex-API file logger."""
    global _logger
    if _logger is not None:
        return _logger

    os.makedirs(_LOG_DIR, exist_ok=True)

    logger = logging.getLogger("synth.cortex_api")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False  # don't bubble into the main synth logger

    if not logger.handlers:
        # Daily rotation aligned with the shared archive naming scheme so the
        # synth-logs MCP / WebUI archive treat cortex_api.log like every other
        # log (dated files, gzip of old days, 7-day retention).
        from core import log_archive
        from core.logging_utils import TimestampedRotatingFileHandler

        handler = TimestampedRotatingFileHandler(
            _LOG_FILE,
            maxBytes=log_archive.DEFAULT_MAX_BYTES,
            maxLines=log_archive.DEFAULT_MAX_LINES,
            backupCount=0,
            encoding="utf-8",
        )
        handler.setLevel(logging.DEBUG)
        # Minimal formatter — the visual separators already carry timestamps.
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)

    _logger = logger
    return logger


def _get_runtime_logger() -> logging.Logger:
    """Return the main runtime logger used for Langfuse diagnostics."""
    global _runtime_logger
    if _runtime_logger is None:
        _runtime_logger = logging.getLogger("synth.langfuse")
    return _runtime_logger


def _warn_langfuse_once(
    key: str,
    message: str,
    *,
    exc: Exception | None = None,
) -> None:
    if key in _langfuse_warning_keys:
        return
    _langfuse_warning_keys.add(key)

    logger = _get_runtime_logger()
    if exc is None:
        logger.warning(message)
        return
    logger.warning("%s: %s", message, exc, exc_info=exc)


class _LangfuseSdkDiagnosticHandler(logging.Handler):
    """Forward Langfuse SDK warnings/errors into the SyntH runtime log.

    The SDK uses the unrelated ``langfuse`` logger hierarchy. SyntH's runtime
    logger deliberately does not propagate to the root logger, so SDK ingestion
    failures otherwise disappear from both ``synth.log`` and
    ``synth_errors.log``.
    """

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        setattr(self, _langfuse_sdk_handler_marker, True)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            runtime_logger = _get_runtime_logger()
            runtime_logger.warning(
                "[langfuse-sdk:%s] %s",
                record.name,
                message,
                exc_info=record.exc_info if record.exc_info else None,
            )
        except Exception:
            # Diagnostics must never interfere with the application's logger.
            pass


def _install_langfuse_sdk_diagnostics() -> None:
    """Route SDK ingestion diagnostics through SyntH's configured logger."""
    try:
        sdk_logger = logging.getLogger("langfuse")
        if not any(
            getattr(handler, _langfuse_sdk_handler_marker, False)
            for handler in sdk_logger.handlers
        ):
            sdk_logger.addHandler(_LangfuseSdkDiagnosticHandler())
        sdk_logger.setLevel(logging.WARNING)
        sdk_logger.propagate = False
    except Exception:
        # Langfuse is optional; logging setup must remain fail-safe.
        pass


def _langfuse_http_response_hook(response: Any) -> None:
    """Log safe, compact details for failed Langfuse HTTP responses."""
    try:
        status = int(getattr(response, "status_code", 0) or 0)
        path = str(getattr(getattr(response, "url", None), "path", "") or "")
        body = ""
        # HTTPX response hooks run before the response body is consumed. Read
        # it here so safe error details are available to the diagnostic log.
        read_fn = getattr(response, "read", None)
        if callable(read_fn):
            read_fn()
        if hasattr(response, "text"):
            body = str(response.text or "")

        # 207 is the normal batch-ingestion response, but it can contain
        # per-event errors. Do not log the full response because future SDK
        # versions may echo request data in an error body.
        has_batch_errors = False
        if status == 207:
            try:
                parsed = json.loads(body)
                has_batch_errors = bool(parsed.get("errors"))
                if has_batch_errors:
                    body = json.dumps(
                        {
                            "errors": parsed.get("errors", [])[:5],
                        },
                        ensure_ascii=False,
                        default=str,
                    )
            except Exception:
                has_batch_errors = bool(body.strip())

        if status < 400 and not has_batch_errors:
            return

        if len(body) > 1000:
            body = body[:1000] + "…"
        _get_runtime_logger().warning(
            "[langfuse-sdk] HTTP delivery response status=%s path=%s body=%s",
            status,
            path or "<unknown>",
            body or "<empty>",
        )
    except Exception:
        # A response hook is observability-only and must never break delivery.
        pass


def _build_langfuse_http_client() -> Any | None:
    """Build the SDK client with a safe response hook when httpx is present."""
    try:
        import httpx

        return httpx.Client(
            event_hooks={"response": [_langfuse_http_response_hook]},
        )
    except Exception as exc:
        _warn_langfuse_once(
            f"langfuse-http-client:{type(exc).__name__}",
            "Could not install Langfuse HTTP diagnostics; using SDK defaults",
            exc=exc,
        )
        return None


def _langfuse_client_health(client: Any) -> str:
    """Return compact private-SDK worker health for diagnostics."""
    try:
        task_manager = getattr(client, "task_manager", None)
        if task_manager is None:
            return "task_manager=unavailable"
        queue = getattr(task_manager, "_ingestion_queue", None)
        queue_size = queue.qsize() if queue is not None else "unknown"
        consumers = getattr(task_manager, "_ingestion_consumers", []) or []
        dead = sum(1 for consumer in consumers if not consumer.is_alive())
        return f"queue={queue_size} consumers={len(consumers)} dead={dead}"
    except Exception as exc:
        return f"health_error={type(exc).__name__}"


_LANGFUSE_SLOW_FLUSH_MS = 10_000
_FLUSH_LOCK = threading.Lock()
_FLUSH_IN_FLIGHT = False


def _flush_langfuse_client(client: Any, *, context: str) -> None:
    """Flush Langfuse on a background thread; never block the caller.

    The flush waits on the Langfuse server's ingestion pipeline, which is not
    always fast. When it is slow, awaiting it inside a turn stalls the reply for
    as long as the server takes — observed live as 40.6 s per cortex API call
    (``flush after cortex API request took 40609ms``), which is exactly the 4x
    reply latency the operator reported while the engine itself answered in 3.7 s.

    Nothing needs the flush to finish: the events are already handed to the SDK's
    queue by the time this is called, so flushing only decides how soon they
    become *queryable* in Langfuse. The turn continues immediately, the flush runs
    on its own thread, and a slow flush is still reported (from that thread) so a
    degraded ingestion pipeline stays visible instead of silently slow.
    """
    global _FLUSH_IN_FLIGHT

    def _run() -> None:
        global _FLUSH_IN_FLIGHT
        try:
            flush_started = time.monotonic()
            flush_fn = getattr(client, "flush", None)
            if callable(flush_fn):
                flush_fn()
            flush_elapsed_ms = (time.monotonic() - flush_started) * 1000
            if flush_elapsed_ms > _LANGFUSE_SLOW_FLUSH_MS:
                _get_runtime_logger().warning(
                    "[langfuse-sdk] flush after %s took %.0fms — the Langfuse "
                    "server (ingestion pipeline / ClickHouse) is the bottleneck; "
                    "SyntH delivered the events, server-side queryability lags",
                    context,
                    flush_elapsed_ms,
                )
            health = _langfuse_client_health(client)
            if "dead=" in health and "dead=0" not in health:
                _warn_langfuse_once(
                    f"langfuse-worker-health:{health}",
                    f"Langfuse worker health is abnormal after {context}: {health}",
                )
        except Exception as exc:
            _warn_langfuse_once(
                f"langfuse-flush:{type(exc).__name__}",
                f"Failed to flush Langfuse client after {context}",
                exc=exc,
            )
        finally:
            with _FLUSH_LOCK:
                _FLUSH_IN_FLIGHT = False

    with _FLUSH_LOCK:
        if _FLUSH_IN_FLIGHT:
            # A flush is already draining the same queue; stacking another one
            # would only add threads for no extra delivery.
            return
        _FLUSH_IN_FLIGHT = True
    threading.Thread(target=_run, name="langfuse-flush", daemon=True).start()


def _ts() -> str:
    """Return a human-readable UTC timestamp."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _pretty_json(obj: Any, *, redact_keys: set[str] | None = None) -> str:
    """Pretty-print a JSON-serialisable object, optionally redacting secrets."""
    if redact_keys is None:
        redact_keys = {"authorization", "api_key", "apikey", "token"}

    def _redact(o: Any) -> Any:
        if isinstance(o, dict):
            return {
                k: ("***" if redact_keys and k.lower() in redact_keys else _redact(v))
                for k, v in o.items()
            }
        if isinstance(o, list):
            return [_redact(i) for i in o]
        return o

    try:
        return json.dumps(_redact(obj), indent=2, ensure_ascii=False, default=str)
    except Exception:
        return str(obj)


def _langfuse_enabled() -> bool:
    # CORTEX_LANGFUSE_ENABLED takes precedence for API-call tracing.
    # Falls back to LANGFUSE_ENABLED to remain backward compatible.
    value = os.getenv("CORTEX_LANGFUSE_ENABLED")
    if value is None:
        value = os.getenv("LANGFUSE_ENABLED", "false")
    return str(value).lower() == "true"


def _cortex_api_log_enabled() -> bool:
    return os.getenv("CORTEX_API_LOG_ENABLED", "false").lower() == "true"


def _langfuse_flush_each_call() -> bool:
    return os.getenv("LANGFUSE_FLUSH_EACH_CALL", "false").lower() == "true"


def _langfuse_redact_payloads() -> bool:
    return os.getenv("CORTEX_LANGFUSE_REDACT_PAYLOADS", "true").lower() == "true"


def _trace_display_content(text: str) -> Any:
    """Expand complete action envelopes for display only, never for execution."""
    if text.lstrip().startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("actions"), list):
                return _redact_sensitive_fields(parsed)
        except (ValueError, RecursionError):
            pass  # Plain text or incomplete JSON stays verbatim.
    return text


def _extension_content_enabled() -> bool:
    # Only an explicit false opts into recording readable extension content.
    return (
        _langfuse_enabled()
        and os.getenv("CORTEX_LANGFUSE_REDACT_PAYLOADS", "").lower() == "false"
    )


def _langfuse_capture_headers() -> bool:
    return os.getenv("CORTEX_LANGFUSE_CAPTURE_HEADERS", "false").lower() == "true"


def _langfuse_capture_generations() -> bool:
    return os.getenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true").lower() == "true"


def _redact_sensitive_fields(data: Any) -> Any:
    redact_keys = {
        "authorization",
        "proxy-authorization",
        "api_key",
        "apikey",
        "x-api-key",
        "token",
        "access_token",
        "refresh_token",
        "secret",
        "password",
    }

    if isinstance(data, dict):
        return {
            key: (
                "***" if key.lower() in redact_keys else _redact_sensitive_fields(value)
            )
            for key, value in data.items()
        }
    if isinstance(data, list):
        return [_redact_sensitive_fields(item) for item in data]
    return data


def _coerce_for_langfuse(data: Any, *, redact_sensitive: bool = False) -> Any:
    if _langfuse_redact_payloads():
        coerced = sanitize_for_log(data)
    else:
        # Keep full text payloads while still normalizing non-JSON-safe bytes.
        coerced = sanitize_for_log(data, max_str_len=10_000_000)

    if redact_sensitive:
        return _redact_sensitive_fields(coerced)
    return coerced


def _coerce_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cache_read_tokens(usage: dict[str, Any]) -> int | None:
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = _coerce_int(details.get("cached_tokens"))
        if cached is not None:
            return cached
    return _coerce_int(usage.get("cache_read_input_tokens"))


def _normalize_langfuse_usage(
    usage: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, int] | None]:
    if not isinstance(usage, dict) or not usage:
        return None, None

    prompt_tokens = _coerce_int(usage.get("prompt_tokens", usage.get("input")))
    completion_tokens = _coerce_int(usage.get("completion_tokens", usage.get("output")))
    total_tokens = _coerce_int(usage.get("total_tokens", usage.get("total")))
    if total_tokens is None and (
        prompt_tokens is not None or completion_tokens is not None
    ):
        total_tokens = (prompt_tokens or 0) + (completion_tokens or 0)

    cache_read_tokens = _cache_read_tokens(usage)

    normalized_usage = {
        key: value
        for key, value in {
            "unit": usage.get("unit"),
            "input": prompt_tokens,
            "output": completion_tokens,
            "total": total_tokens,
            "input_cost": _coerce_float(
                usage.get("input_cost", usage.get("prompt_cost"))
            ),
            "output_cost": _coerce_float(
                usage.get("output_cost", usage.get("completion_cost"))
            ),
            "total_cost": _coerce_float(usage.get("total_cost")),
        }.items()
        if value is not None
    }

    usage_details: dict[str, int] = {}
    if prompt_tokens is not None:
        usage_details["prompt_tokens"] = prompt_tokens
    if completion_tokens is not None:
        usage_details["completion_tokens"] = completion_tokens
    if total_tokens is not None:
        usage_details["total_tokens"] = total_tokens
    if cache_read_tokens is not None:
        usage_details["cache_read_input_tokens"] = cache_read_tokens

    for key, value in usage.items():
        if key in {
            "unit",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "input",
            "output",
            "total",
            "input_cost",
            "output_cost",
            "total_cost",
            "prompt_cost",
            "completion_cost",
            "prompt_tokens_details",
            "cache_read_input_tokens",
        }:
            continue
        numeric_value = _coerce_int(value)
        if numeric_value is not None:
            usage_details.setdefault(key, numeric_value)

    return normalized_usage or None, usage_details or None


def _build_langfuse_output_payload(
    *,
    body: dict[str, Any] | str | None,
    error: str | None,
    status: int | None,
) -> dict[str, Any] | str:
    if error:
        payload: dict[str, Any] = {"error": error}
        if status is not None:
            payload["status"] = status
        if body is not None and (not isinstance(body, str) or body.strip()):
            payload["response_body"] = body
        return payload

    if body is None:
        return {"empty_response": True, "reason": "body_none"}

    if isinstance(body, str) and not body.strip():
        return {"empty_response": True, "reason": "body_empty_string"}

    return body


def _serialized_size_chars(value: Any) -> int | None:
    try:
        return len(
            json.dumps(
                value,
                ensure_ascii=False,
                default=str,
                separators=(",", ":"),
            )
        )
    except Exception:
        try:
            return len(str(value))
        except Exception:
            return None


def _count_tool_declarations(value: Any) -> int:
    if isinstance(value, list):
        nested_count = sum(_count_tool_declarations(item) for item in value)
        return nested_count or len(value)
    if not isinstance(value, dict):
        return 0
    if isinstance(value.get("function"), dict):
        return 1
    for key in ("functionDeclarations", "function_declarations"):
        declarations = value.get(key)
        if isinstance(declarations, list):
            return len(declarations)
    if "name" in value and ("parameters" in value or "parameters_json_schema" in value):
        return 1
    return 1 if value else 0


def _extract_tool_prompt_metadata(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict) or not payload:
        return {}

    total_chars = 0
    present = False
    for key in (
        "tools",
        "tool_declarations",
        "tool_choice",
        "toolChoice",
        "tool_config",
        "toolConfig",
    ):
        value = payload.get(key)
        if value in (None, "", [], {}):
            continue
        present = True
        size_chars = _serialized_size_chars(value)
        if size_chars is not None:
            total_chars += size_chars

    if not present:
        return {}

    metadata: dict[str, Any] = {"tool_prompt_size_chars": total_chars}
    tools_value = payload.get("tools")
    tool_count = _count_tool_declarations(tools_value)
    if tool_count > 0:
        metadata["tool_declaration_count"] = tool_count
    return metadata


def set_langfuse_turn_context(context: dict[str, Any] | None) -> None:
    """Bind per-turn attribution context for the next Langfuse traces.

    The engine bridge calls this once per LLM turn so every
    ``log_cortex_request``/``log_cortex_response`` pair that follows — including
    retries and nested calls such as TTS — is attributed to the same
    conversation. Keys consumed: ``user_id``, ``username``, ``usertag``,
    ``interface_path``, ``interface_name``, ``chat_type``, ``scope``, ``mode``,
    ``input_source``.
    """
    _langfuse_turn_ctx.set(dict(context or {}))


def get_langfuse_turn_context() -> dict[str, Any]:
    """Return a copy of the current per-turn attribution context."""
    return dict(_langfuse_turn_ctx.get())


def _extract_model_parameters(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract common sampling parameters from a provider request payload.

    These populate Langfuse's ``model_parameters`` column so the model-params
    graph is not empty. Only JSON-scalar values are kept (the SDK's
    ``model_parameters`` expects ``str|int|float|bool`` map values), and unknown
    keys are ignored rather than risking a malformed value.
    """
    if not isinstance(payload, dict):
        return None
    keys = (
        "temperature",
        "top_p",
        "top_k",
        "max_tokens",
        "max_completion_tokens",
        "presence_penalty",
        "frequency_penalty",
        "seed",
        "stream",
    )
    params: dict[str, Any] = {}
    for key in keys:
        value = payload.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool) or isinstance(value, (str, int, float)):
            params[key] = value
    return params or None


def _get_langfuse_client() -> Any | None:
    global _langfuse_client
    if _langfuse_client is not None:
        return _langfuse_client

    if not _langfuse_enabled():
        return None

    try:
        _install_langfuse_sdk_diagnostics()
        langfuse_module = import_module("langfuse")
        langfuse_cls = getattr(langfuse_module, "Langfuse", None)
        if langfuse_cls is None:
            _warn_langfuse_once(
                "langfuse-missing-class",
                "Langfuse tracing is enabled but the installed langfuse package does not expose Langfuse().",
            )
            return None
        http_client = _build_langfuse_http_client()
        if http_client is None:
            _langfuse_client = langfuse_cls()
        else:
            _langfuse_client = langfuse_cls(httpx_client=http_client)
        return _langfuse_client
    except Exception as exc:
        _warn_langfuse_once(
            f"langfuse-client-init:{type(exc).__name__}",
            "Failed to initialize Langfuse client",
            exc=exc,
        )
        return None


def _push_langfuse_request(
    *,
    engine: str,
    model: str,
    url: str,
    headers: dict[str, str] | None,
    payload: dict[str, Any] | None,
) -> str:
    request_id = uuid4().hex[:12]
    trace: Any | None = None
    turn_context = get_langfuse_turn_context()

    # Stable per-conversation session: group traces of one chat under the same
    # session id so Langfuse's Sessions view and session-level graphs work.
    # Falls back to a per-request session id when no interface context is bound.
    interface_path = str(turn_context.get("interface_path") or "")
    if interface_path:
        session_id = f"chat:{interface_path}"
    else:
        session_id = f"{engine}:{request_id}"

    user_id = (
        str(turn_context.get("user_id") or "")
        or str(turn_context.get("username") or "")
        or str(turn_context.get("usertag") or "")
        or None
    )

    tags: list[str] = [f"engine:{engine}"]
    if model:
        tags.append(f"model:{model}")
    interface_name = str(turn_context.get("interface_name") or "")
    if interface_name:
        tags.append(f"interface:{interface_name}")
    mode = str(turn_context.get("mode") or "")
    if mode:
        tags.append(f"mode:{mode}")
    scope = str(turn_context.get("scope") or "")
    if scope:
        tags.append(f"scope:{scope}")

    request_metadata: dict[str, Any] = {
        "request_id": request_id,
        "engine": engine,
        "model": model,
        "url": url,
        **_extract_tool_prompt_metadata(payload),
    }
    for key in (
        "user_id",
        "username",
        "usertag",
        "interface_path",
        "interface_name",
        "chat_type",
        "scope",
        "mode",
        "input_source",
    ):
        value = turn_context.get(key)
        if value:
            request_metadata[key] = value

    model_parameters = _extract_model_parameters(payload)

    client = _get_langfuse_client()
    if client is not None:
        try:
            trace = client.trace(
                name=f"cortex_api:{engine}",
                session_id=session_id,
                user_id=user_id,
                tags=tags,
                version=os.getenv("SYNTH_VERSION") or "dev",
                metadata=request_metadata,
            )
            if trace is not None and hasattr(trace, "update"):
                update_kwargs: dict[str, Any] = {
                    "input": _coerce_for_langfuse(payload or {}),
                    "metadata": dict(request_metadata),
                }
                if _langfuse_capture_headers() and headers:
                    update_kwargs["metadata"]["headers"] = _coerce_for_langfuse(
                        headers,
                        redact_sensitive=True,
                    )
                trace.update(**update_kwargs)
        except Exception as exc:
            _warn_langfuse_once(
                f"langfuse-request-trace:{type(exc).__name__}",
                f"Failed to create or update Langfuse request trace for engine={engine}",
                exc=exc,
            )
            trace = None

    stack = list(_langfuse_ctx.get())
    stack.append(
        {
            "request_id": request_id,
            "trace": trace,
            "engine": engine,
            "model": model,
            "url": url,
            "headers": headers,
            "input_payload": payload,
            "request_metadata": request_metadata,
            "model_parameters": model_parameters,
            "started_at_monotonic": time.monotonic(),
            "started_at_utc": datetime.now(timezone.utc),
        }
    )
    _langfuse_ctx.set(stack)
    return request_id


def _pop_langfuse_request(*, engine: str, model: str) -> dict[str, Any] | None:
    stack = list(_langfuse_ctx.get())
    if not stack:
        return None

    # First pass: exact engine+model match.
    for idx in range(len(stack) - 1, -1, -1):
        item = stack[idx]
        if item.get("engine") == engine and (not model or item.get("model") == model):
            popped = stack.pop(idx)
            _langfuse_ctx.set(stack)
            return popped

    # Second pass: same engine regardless of model to tolerate model-label drift
    # between request and response call sites.
    for idx in range(len(stack) - 1, -1, -1):
        item = stack[idx]
        if item.get("engine") == engine:
            popped = stack.pop(idx)
            _langfuse_ctx.set(stack)
            return popped

    # Do not pop unrelated requests; keep stack stable for the correct responder.
    return None


def sanitize_for_log(data: Any, *, max_str_len: int = 500) -> Any:
    """Deep-copy *data*, replacing large strings and bytes with size placeholders.

    Called automatically by ``log_cortex_request``; callers may also call it
    directly to produce compact dicts for other purposes.
    """
    if isinstance(data, dict):
        return {
            k: sanitize_for_log(v, max_str_len=max_str_len) for k, v in data.items()
        }
    if isinstance(data, (list, tuple)):
        return [sanitize_for_log(item, max_str_len=max_str_len) for item in data]
    if isinstance(data, str) and len(data) > max_str_len:
        return f"<string: {len(data)} chars>"
    if isinstance(data, bytes):
        return f"<bytes: {len(data)} bytes>"
    return data


# ── Public helpers ────────────────────────────────────────────────────────


def log_cortex_request(
    engine: str,
    *,
    model: str = "",
    url: str = "",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    trace_messages: list[dict[str, Any]] | None = None,
) -> None:
    """Log a cortex API request in human-readable form."""
    file_log_enabled = _cortex_api_log_enabled()
    lf_enabled = _langfuse_enabled()
    if not file_log_enabled and not lf_enabled:
        return

    logger = _get_logger() if file_log_enabled else None
    # Keep extension plaintext out of the file logger, even with full tracing.
    trace_payload = payload
    if trace_messages is not None and _extension_content_enabled():
        trace_payload = {
            **(payload or {}),
            "messages": _redact_sensitive_fields(trace_messages),
        }
    request_id = _push_langfuse_request(
        engine=engine,
        model=model,
        url=url,
        headers=headers,
        payload=trace_payload,
    )

    if lf_enabled and _langfuse_flush_each_call():
        client = _get_langfuse_client()
        if client is not None:
            _flush_langfuse_client(client, context="cortex API request")

    if logger is None:
        return

    tag = f"engine={engine} model={model}"
    sep = "═" * _WIDTH
    lines = [
        f"\n{sep}",
        f"  REQUEST  [{_ts()}]  {tag} request_id={request_id}",
        f"{sep}",
    ]
    if url:
        lines.append(f"URL: {url}")
    if headers:
        lines.append(f"Headers: {_pretty_json(headers)}")
    if payload:
        lines.append(f"Payload:\n{_pretty_json(sanitize_for_log(payload))}")
    logger.debug("\n".join(lines))


def validated_cache_worker(value: object) -> str | None:
    if (
        isinstance(value, str)
        and len(value) == 16
        and all(c in "0123456789abcdef" for c in value)
    ):
        return value
    return None


def log_cortex_response(
    engine: str,
    *,
    model: str = "",
    status: int | None = None,
    body: dict[str, Any] | str | None = None,
    usage: dict[str, Any] | None = None,
    error: str | None = None,
    elapsed_ms: float | None = None,
    trace_content: str | None = None,
    cache_worker: str | None = None,
) -> None:
    """Log a cortex API response in human-readable form."""
    file_log_enabled = _cortex_api_log_enabled()
    lf_enabled = _langfuse_enabled()
    if not file_log_enabled and not lf_enabled:
        return

    logger = _get_logger() if file_log_enabled else None
    lf_item = _pop_langfuse_request(engine=engine, model=model)
    if lf_enabled and lf_item is None:
        _warn_langfuse_once(
            f"langfuse-response-context:{engine}",
            "Langfuse response had no matching request context for "
            f"engine={engine} model={model}; response payload was not attached",
        )
    request_id = lf_item.get("request_id") if isinstance(lf_item, dict) else None

    trace = lf_item.get("trace") if isinstance(lf_item, dict) else None
    input_payload = lf_item.get("input_payload") if isinstance(lf_item, dict) else None
    headers = lf_item.get("headers") if isinstance(lf_item, dict) else None
    request_metadata = (
        lf_item.get("request_metadata") if isinstance(lf_item, dict) else None
    )
    model_parameters = (
        lf_item.get("model_parameters") if isinstance(lf_item, dict) else None
    )
    url = lf_item.get("url") if isinstance(lf_item, dict) else ""
    started = lf_item.get("started_at_monotonic") if isinstance(lf_item, dict) else None
    started_utc = lf_item.get("started_at_utc") if isinstance(lf_item, dict) else None

    worker = validated_cache_worker(cache_worker)
    if worker and engine.startswith("chutes:"):
        request_metadata = {**(request_metadata or {}), "cache_worker": worker}

    trace_body = body
    if (
        trace_content is not None
        and isinstance(body, dict)
        and _extension_content_enabled()
    ):
        trace_body = {**body, "content": _trace_display_content(trace_content)}
    output_payload = _build_langfuse_output_payload(
        body=trace_body,
        error=error,
        status=status,
    )

    normalized_langfuse_usage, normalized_langfuse_usage_details = (
        _normalize_langfuse_usage(usage)
    )

    # Backfill elapsed if caller did not provide it.
    if elapsed_ms is None and isinstance(started, float):
        elapsed_ms = max(0.0, (time.monotonic() - started) * 1000.0)

    if trace is not None:
        try:
            response_metadata: dict[str, Any] = {}
            if isinstance(request_metadata, dict):
                response_metadata.update(request_metadata)
            response_metadata.update(
                {
                    "status": status,
                    "error": error,
                    "elapsed_ms": elapsed_ms,
                    "usage": normalized_langfuse_usage_details or usage or {},
                    "engine": engine,
                    "model": model,
                    "url": url,
                }
            )
            if hasattr(trace, "update"):
                try:
                    trace.update(
                        output=_coerce_for_langfuse(output_payload),
                        metadata=response_metadata,
                    )
                except Exception as exc:
                    _warn_langfuse_once(
                        f"langfuse-response-update:{type(exc).__name__}",
                        f"Failed to update Langfuse response trace for engine={engine}",
                        exc=exc,
                    )

            # Emit a generation record to populate model/token columns.
            if _langfuse_capture_generations() and hasattr(trace, "generation"):
                generation_metadata: dict[str, Any] = {}
                if isinstance(request_metadata, dict):
                    generation_metadata.update(request_metadata)
                generation_metadata.update(
                    {
                        "request_id": request_id,
                        "engine": engine,
                        "status": status,
                        "error": error,
                        "url": url,
                    }
                )
                gen_kwargs: dict[str, Any] = {
                    "name": f"completion:{engine}",
                    "model": model or None,
                    "input": _coerce_for_langfuse(input_payload or {}),
                    "output": _coerce_for_langfuse(output_payload),
                    "metadata": generation_metadata,
                }
                if model_parameters:
                    gen_kwargs["model_parameters"] = model_parameters
                if normalized_langfuse_usage is not None:
                    gen_kwargs["usage"] = normalized_langfuse_usage
                if normalized_langfuse_usage_details is not None:
                    gen_kwargs["usage_details"] = normalized_langfuse_usage_details
                if elapsed_ms is not None:
                    gen_kwargs["metadata"]["elapsed_ms"] = elapsed_ms
                if isinstance(started_utc, datetime):
                    gen_kwargs["start_time"] = started_utc
                    gen_kwargs["end_time"] = datetime.now(timezone.utc)
                if _langfuse_capture_headers() and headers:
                    gen_kwargs["metadata"]["headers"] = _coerce_for_langfuse(
                        headers,
                        redact_sensitive=True,
                    )
                try:
                    trace.generation(**gen_kwargs)
                except TypeError:
                    # Keep compatibility with slightly different SDK signatures.
                    gen_kwargs.pop("usage_details", None)
                    try:
                        trace.generation(**gen_kwargs)
                    except TypeError:
                        gen_kwargs.pop("usage", None)
                        try:
                            trace.generation(**gen_kwargs)
                        except TypeError:
                            gen_kwargs.pop("start_time", None)
                            gen_kwargs.pop("end_time", None)
                            trace.generation(**gen_kwargs)
                except Exception as exc:
                    _warn_langfuse_once(
                        f"langfuse-generation:{type(exc).__name__}",
                        f"Failed to create Langfuse generation for engine={engine}",
                        exc=exc,
                    )
        except Exception as exc:
            _warn_langfuse_once(
                f"langfuse-response-trace:{type(exc).__name__}",
                f"Failed to prepare Langfuse response trace for engine={engine}",
                exc=exc,
            )

    client = _get_langfuse_client()
    if client is not None and _langfuse_flush_each_call():
        _flush_langfuse_client(client, context="cortex API call")

    if logger is None:
        return

    parts = [f"engine={engine}"]
    if model:
        parts.append(f"model={model}")
    if status is not None:
        parts.append(f"status={status}")
    if elapsed_ms is not None:
        parts.append(f"elapsed={elapsed_ms:.0f}ms")
    if request_id:
        parts.append(f"request_id={request_id}")
    if usage:
        prompt_tok = usage.get("prompt_tokens", "?")
        comp_tok = usage.get("completion_tokens", "?")
        cache_read = _cache_read_tokens(usage)
        tok_str = f"prompt={prompt_tok} completion={comp_tok}"
        if cache_read is not None:
            tok_str += f" cache_read={cache_read}"
        parts.append(f"tokens=[{tok_str}]")

    tag = "  ".join(parts)
    sep = "─" * _WIDTH
    lines = [
        f"{sep}",
        f"  RESPONSE [{_ts()}]  {tag}",
        f"{sep}",
    ]
    if error:
        lines.append(f"ERROR: {error}")
    if body:
        if isinstance(body, str):
            # Likely the raw LLM content string — wrap for readability
            lines.append(textwrap.fill(body, width=120))
        else:
            lines.append(_pretty_json(body))
    logger.debug("\n".join(lines))
