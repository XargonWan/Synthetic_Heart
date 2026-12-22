"""One bounded model call for an extension (capability ``model.complete``).

Some extensions need a small, scoped model call: updating a scene after a reply,
summarising a card, checking a fact.  ``turns.request`` is not that: it starts a
full persona turn on the extension's own interface with tools.  ``model.complete``
runs a raw chat completion on the Core's active cortex engine for the current
scope, with hard limits on size and time:

    ``{"messages": [{"role", "content"}, ...], "max_tokens": 512, "timeout": 10,
       "scope": ""}`` -> ``{"text": "..."}``

It uses the same engine resolution as Recon/Debrief (``get_active_cortex_scope``
and ``scope_model_override``), never loads a backend synchronously on the event
loop, and is rate-limited per extension on top of the gateway limits.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections import deque
from collections.abc import Mapping
from typing import Any, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param

CAP_MODEL = "model.complete"
MAX_MESSAGES = 12
MAX_CONTENT = 8000
MAX_TOTAL = 16000
MAX_TOKENS = 2048
MAX_TIMEOUT = 60.0
RATE_LIMIT = 30
RATE_WINDOW = 60.0
_ROLES = ("system", "user", "assistant")
_SCOPES = ("", "trainer", "grillo", "vessel")


class ModelPort(Protocol):
    async def complete(
        self,
        *,
        extension_id: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        timeout: float,
        scope: str,
    ) -> str: ...


def validate_messages(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list) or not raw:
        raise RpcError(ErrorCode.INVALID_PARAMS, "messages must be a non-empty list")
    if len(raw) > MAX_MESSAGES:
        raise RpcError(ErrorCode.INVALID_PARAMS, f"at most {MAX_MESSAGES} messages")
    messages: list[dict[str, str]] = []
    total = 0
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"messages[{index}] must be an object"
            )
        role = item.get("role")
        content = item.get("content")
        if role not in _ROLES:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"messages[{index}].role must be one of {', '.join(_ROLES)}",
            )
        if not isinstance(content, str) or not content.strip():
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"messages[{index}].content must be a non-empty string",
            )
        if len(content) > MAX_CONTENT:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"messages[{index}].content is longer than {MAX_CONTENT} characters",
            )
        total += len(content)
        if total > MAX_TOTAL:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"the messages total more than {MAX_TOTAL} characters",
            )
        messages.append({"role": str(role), "content": content})
    return messages


class CoreModelPort:
    """The Core side of ``model.complete``."""

    async def complete(
        self,
        *,
        extension_id: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        timeout: float,
        scope: str,
    ) -> str:
        from core.config import (
            get_active_cortex_scope,
            scope_model_override,
        )
        from core.cortex_registry import get_cortex_registry

        engine_name, model = await get_active_cortex_scope(scope=scope or None)
        engine = get_cortex_registry().get_engine(engine_name)
        if engine is None:
            raise RpcError(
                ErrorCode.UNAVAILABLE,
                f"no cortex engine is available for scope {scope!r}",
            )
        options: dict[str, Any] = {"timeout": timeout, "max_tokens": max_tokens}
        parameters = inspect.signature(engine.generate_response).parameters
        if not any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()
        ):
            options = {k: v for k, v in options.items() if k in parameters}
        try:
            with scope_model_override(engine, model):
                response = await asyncio.wait_for(
                    engine.generate_response(messages, **options),
                    timeout=timeout,
                )
        except asyncio.TimeoutError:
            raise RpcError(
                ErrorCode.TIMEOUT, f"the model call took longer than {timeout:.0f}s"
            ) from None
        except RpcError:
            raise
        except Exception as exc:  # noqa: BLE001 - engine errors become a clean failure
            raise RpcError(
                ErrorCode.INTERNAL_ERROR, f"model call failed: {type(exc).__name__}"
            ) from None
        text = response if isinstance(response, str) else str(response or "")
        return text[:MAX_TOTAL]


def register_model_api(
    gateway: Gateway, port: ModelPort | None = None, *, clock: Any = time.monotonic
) -> None:
    """Register ``model.complete`` on the gateway."""
    port = port or CoreModelPort()
    recent: dict[str, deque[float]] = {}

    async def complete(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        messages = validate_messages(args["messages"])
        scope = str(args.get("scope") or "")
        if scope not in _SCOPES:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"scope must be one of {', '.join(repr(s) for s in _SCOPES)}",
            )
        now = clock()
        calls = recent.setdefault(ctx.extension_id, deque())
        while calls and now - calls[0] > RATE_WINDOW:
            calls.popleft()
        if len(calls) >= RATE_LIMIT:
            gateway.record(ctx.extension_id, CAP_MODEL, "denied", "rate limited")
            raise RpcError(
                ErrorCode.RATE_LIMITED,
                f"at most {RATE_LIMIT} model calls per {int(RATE_WINDOW)} seconds",
            )
        calls.append(now)
        text = await port.complete(
            extension_id=ctx.extension_id,
            messages=messages,
            max_tokens=int(args["max_tokens"]),
            timeout=float(args["timeout"]),
            scope=scope,
        )
        return {"text": str(text)}

    gateway.register(
        ApiMethod(
            CAP_MODEL,
            CAP_MODEL,
            (
                Param("messages", "json"),
                Param(
                    "max_tokens",
                    "int",
                    required=False,
                    default=512,
                    minimum=1,
                    maximum=MAX_TOKENS,
                ),
                Param(
                    "timeout",
                    "float",
                    required=False,
                    default=10.0,
                    minimum=1.0,
                    maximum=MAX_TIMEOUT,
                ),
                Param("scope", "str", required=False, default="", max_length=20),
            ),
            complete,
            "Run one bounded model call on the active cortex engine and return its text.",
            timeout=MAX_TIMEOUT + 5.0,
        )
    )
