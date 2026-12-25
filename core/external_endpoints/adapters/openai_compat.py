# core/external_endpoints/adapters/openai_compat.py
"""Adapter for OpenAI-compatible endpoints.

Works with any service exposing the OpenAI Chat Completions API:
Ollama, LM Studio, OpenRouter, vLLM, Groq, Together AI, Grok/xAI,
the external Zen LLM Engine, and OpenAI itself.

Uses the ``openai`` SDK (``base_url`` override) so auth headers,
retry logic, and streaming are all handled by the SDK.
"""

from __future__ import annotations

import asyncio
import re
import time as _time
from typing import Any, AsyncIterator
from urllib.parse import urlparse, urlunparse

import httpx
from core.cortex_api_logger import (
    log_cortex_request,
    log_cortex_response,
)
from core.logging_utils import log_debug, log_info, log_warning

from core.external_endpoints.adapters.base import (
    BaseProtocolAdapter,
    ChatResponse,
    ModelInfo,
)

# Endpoints that are known to support audio/speech (best-effort heuristic)
_KNOWN_TTS_PATHS = ["/audio/speech", "/v1/audio/speech"]
_KNOWN_STT_PATHS = ["/audio/transcriptions", "/v1/audio/transcriptions"]

# Vision probing is a FALLBACK for endpoints that declare no capability
# metadata: each attempt posts an image to a chat model.  Bound it by both an
# attempt count and a wall-clock budget so a large model catalogue cannot make
# one probe run cost 15 s per model.
_VISION_PROBE_LIMIT = 10
_VISION_PROBE_BUDGET_SECONDS = 30.0

# Declared provider capability flags -> SyntH subsystem flags.  Providers name
# the same fact differently (a flat ``vision`` vs ``supportsVision``); this is a
# field-name alias table over declared metadata, never a guess from model names.
_CAPABILITY_ALIASES: dict[str, str] = {
    "supportsvision": "vision",
    "supportsimageinput": "vision",
    "supportsimage": "vision",
    "supportsimages": "vision",
    "supportsmultipleimages": "vision",
    "supportsvideoinput": "vision",
}

# Matches <think>…</think>, <thinking>…</thinking>, and <thought>…</thought>
# blocks produced by reasoning models (Qwen3.5, DeepSeek-R1, etc.) when thinking
# leaks into content despite enable_thinking=False.
_THINKING_RE = re.compile(
    r"<(?:think(?:ing)?|thought)>.*?</(?:think(?:ing)?|thought)>",
    re.DOTALL | re.IGNORECASE,
)
# Some models drop the opening tag and emit a reasoning preamble terminated by a
# lone closing tag (e.g. "reasoning… </thought>{json}"). Strip everything up to
# and including the first such closing tag.
_THINKING_LEADING_CLOSE_RE = re.compile(
    r"^.*?</(?:think(?:ing)?|thought)>\s*", re.DOTALL | re.IGNORECASE
)


def _strip_thinking(text: str) -> str:
    cleaned = _THINKING_RE.sub("", text)
    cleaned = _THINKING_LEADING_CLOSE_RE.sub("", cleaned, count=1)
    return cleaned.strip()


class OpenAICompatAdapter(BaseProtocolAdapter):
    """Adapter for any OpenAI-compatible REST endpoint."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        timeout: float = 60.0,
        headers: dict[str, str] | None = None,
        *,
        provider_tag: str = "openai_compat",
    ) -> None:
        self._extra_headers = dict(headers or {})
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key or "sk-nokey"
        self._timeout = timeout
        self._client: Any = None
        self._last_completion_metadata: dict[str, Any] = {}
        # Labels the cortex-API log and Langfuse trace with the real provider
        # (e.g. "chutes") instead of the generic wire protocol.
        self._provider_tag = provider_tag or "openai_compat"

    def _engine_tag(self) -> str:
        return f"{self._provider_tag}:{self._engine_label or 'default'}"

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                from openai import AsyncOpenAI

                http_client = httpx.AsyncClient(
                    timeout=httpx.Timeout(self._timeout or 300.0),
                )
                # OpenRouter attributes usage by app from these headers;
                # without them the dashboard shows "unknown application".
                # Other OpenAI-compatible servers ignore unknown headers.
                default_headers: dict[str, str] = {}
                host = (urlparse(self._base_url).hostname or "").lower()
                if "openrouter" in host:
                    default_headers = {
                        "HTTP-Referer": "https://github.com/XargonWan/Synthetic_Heart",
                        "X-Title": "Synthetic Heart",
                    }
                # ``extra_config.headers`` (the old OPENAPI_CUSTOM_HEADERS) wins.
                default_headers.update(self._extra_headers)
                self._client = AsyncOpenAI(
                    base_url=self._sdk_base_url(),
                    api_key=self._api_key,
                    timeout=self._timeout,
                    http_client=http_client,
                    default_headers=default_headers,
                )
            except ImportError as exc:
                raise RuntimeError(
                    "[openai_compat] The 'openai' package is required."
                ) from exc
        return self._client

    def _sdk_base_url(self) -> str:
        """Return base_url normalized to end with /v1 for the OpenAI SDK."""
        url = self._base_url.rstrip("/")
        if not url.endswith("/v1"):
            url = f"{url}/v1"
        return url

    def _http_chat_urls(self) -> list[str]:
        """Return ordered candidate chat URLs for direct HTTP calls."""
        parsed = urlparse(self._base_url)
        base_path = parsed.path.rstrip("/")

        if base_path.endswith("/v1"):
            candidates = [
                f"{base_path}/chat/completions",
                f"{base_path}/chat",
                "/api/v1/chat/completions",
                "/api/v1/chat",
            ]
        else:
            candidates = [
                f"{base_path}/v1/chat/completions",
                f"{base_path}/v1/chat",
                f"{base_path}/chat/completions",
                f"{base_path}/chat",
                f"{base_path}/api/v1/chat/completions",
                f"{base_path}/api/v1/chat",
            ]

        urls: list[str] = []
        seen: set[str] = set()
        for path in candidates:
            url = urlunparse(parsed._replace(path=path))
            if url not in seen:
                seen.add(url)
                urls.append(url)
        return urls

    def _http_chat_url(self) -> str:
        """Return the first candidate chat URL for direct HTTP calls."""
        return self._http_chat_urls()[0]

    @staticmethod
    def _extract_tool_call_actions(message: Any) -> str:
        """Normalize OpenAI tool_calls payloads into SyntH action JSON."""
        from core.prompt_renderers import OpenAIRenderer

        content = ""
        tool_calls_raw: Any = None

        if isinstance(message, dict):
            content = _strip_thinking(str(message.get("content") or ""))
            tool_calls_raw = message.get("tool_calls")
        else:
            content = _strip_thinking(str(getattr(message, "content", "") or ""))
            tool_calls_raw = getattr(message, "tool_calls", None)

        tool_calls: list[dict[str, Any]] = []
        for tool_call in tool_calls_raw or []:
            if isinstance(tool_call, dict):
                function = tool_call.get("function") or {}
                tool_calls.append(
                    {
                        "id": tool_call.get("id"),
                        "type": tool_call.get("type") or "function",
                        "function": {
                            "name": function.get("name"),
                            "arguments": function.get("arguments") or "{}",
                        },
                    }
                )
                continue

            function_obj = getattr(tool_call, "function", None)
            if function_obj is None:
                continue
            tool_calls.append(
                {
                    "id": getattr(tool_call, "id", None),
                    "type": getattr(tool_call, "type", "function"),
                    "function": {
                        "name": getattr(function_obj, "name", None),
                        "arguments": getattr(function_obj, "arguments", "{}") or "{}",
                    },
                }
            )

        parsed = OpenAIRenderer.parse_tool_call_response(
            {
                "choices": [
                    {
                        "message": {
                            "content": content,
                            "tool_calls": tool_calls,
                        }
                    }
                ]
            }
        )
        return str(parsed or "").strip()

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------

    def _is_venice_endpoint(self) -> bool:
        """Return whether this OpenAI-compatible adapter targets Venice.

        Venice keeps its provider-specific request options in the nested
        ``venice_parameters`` object.  Do not send that object to arbitrary
        OpenAI-compatible servers: many of them reject unknown request keys.
        The URL is the primary signal; the engine label is a fallback for
        installations that route Venice through a local proxy URL.
        """
        try:
            host = (urlparse(self._base_url).hostname or "").lower()
        except Exception:
            host = ""
        label = str(getattr(self, "_engine_label", "") or "").lower()
        return (
            host == "api.venice.ai"
            or host.endswith(".venice.ai")
            or label.startswith("venice")
        )

    def _is_chutes_endpoint(self) -> bool:
        """Return whether this adapter targets the Chutes inference gateway.

        ``probe.get_adapter_for_endpoint`` sets ``provider_tag`` to ``chutes``
        (plain) or ``chutes_e2ee``; the host is a fallback for hand-built
        adapters. Chutes needs the vLLM-style ``chat_template_kwargs`` thinking
        switch, unlike Venice's nested envelope.
        """
        if str(getattr(self, "_provider_tag", "") or "").lower().startswith("chutes"):
            return True
        try:
            host = (urlparse(self._base_url).hostname or "").lower()
        except Exception:
            host = ""
        return host == "llm.chutes.ai" or host.endswith(".chutes.ai")

    def _resolve_disable_thinking(
        self, kwargs: dict[str, Any], extra_body: dict[str, Any] | None = None
    ) -> bool:
        """Translate SyntH's thinking alias to the Venice request envelope.

        SyntH exposes ``enable_thinking`` as the readable opt-in setting, but
        Venice accepts only ``venice_parameters.disable_thinking``.  Keep the
        translation at the adapter boundary so neither internal alias leaks
        into action payloads or middleware.  Non-Venice OpenAI-compatible
        endpoints receive no Venice-specific key.

        Also suppresses ``include_venice_system_prompt``: Venice injects its own
        system prompt alongside the caller's by default, and that injected
        prompt identifies the model by name (``model`` id).  A persona model has
        been observed leaking that identity into its roleplay output
        ("Gemma 4 Uncensored — I mean, Dee..."), so the Venice-supplied system
        prompt is explicitly disabled for SyntH prompts.
        """
        body = extra_body if isinstance(extra_body, dict) else {}
        enabled = kwargs.pop("enable_thinking", None)
        legacy_disabled = kwargs.pop("disable_thinking", None)
        effort = kwargs.pop("reasoning_effort", None)
        body.pop("enable_thinking", None)
        top_level_disabled = body.pop("disable_thinking", None)
        if effort is None:
            effort = body.pop("reasoning_effort", None)
        effort = str(effort or "").strip().lower()
        venice_body = body.get("venice_parameters")
        nested_disabled = (
            venice_body.get("disable_thinking")
            if isinstance(venice_body, dict)
            else None
        )

        if effort:
            # The explicit reasoning-effort setting wins over the legacy bool
            # aliases. "none" means no reasoning where the model supports it.
            disabled = effort == "none"
        elif enabled is not None:
            disabled = not bool(enabled)
        elif legacy_disabled is not None:
            disabled = bool(legacy_disabled)
        elif nested_disabled is not None:
            disabled = bool(nested_disabled)
        elif top_level_disabled is not None:
            disabled = bool(top_level_disabled)
        else:
            disabled = True

        if self._is_venice_endpoint():
            if not isinstance(venice_body, dict):
                venice_body = {}
            venice_body["disable_thinking"] = disabled
            # Venice injects its own system prompt (which names the model) by
            # default; disable it so the model identity never reaches the
            # persona conversation. Documented Venice parameter.
            venice_body["include_venice_system_prompt"] = False
            body["venice_parameters"] = venice_body
        else:
            # A top-level disable_thinking is invalid for Venice and is also
            # not a portable OpenAI-compatible extension.  Drop it for other
            # providers rather than turning a default-off setting into a 400.
            body.pop("venice_parameters", None)
            if self._is_chutes_endpoint():
                # Chutes reasoning chutes (GLM, Qwen, DeepSeek, Kimi, ...)
                # default thinking ON. The provider-facing switch is vLLM's
                # chat_template_kwargs, not a top-level key: GLM/Qwen templates
                # read `enable_thinking`, Kimi/MiMo/DeepSeek templates read
                # `thinking`, and the Chutes gateway normalizes the two. Send
                # both, but never override a value the endpoint configured.
                # This travels inside the encrypted payload under E2E too.
                template_kwargs = body.get("chat_template_kwargs")
                if not isinstance(template_kwargs, dict):
                    template_kwargs = {}
                template_kwargs.setdefault("enable_thinking", not disabled)
                template_kwargs.setdefault("thinking", not disabled)
                body["chat_template_kwargs"] = template_kwargs
                if effort in {"low", "medium", "high", "max"}:
                    # Chutes/GLM expose low|high|max (GLM-5.3 cannot disable
                    # thinking at all); map OpenAI's "medium" onto "high".
                    body["reasoning_effort"] = (
                        "high" if effort == "medium" else effort
                    )
                # "none"/absent: no top-level reasoning_effort. Switchable
                # models honour chat_template_kwargs=False; always-on models
                # (GLM-5.3) ignore it and keep their lightest default.
            elif effort in {"low", "medium", "high"}:
                body["reasoning_effort"] = effort
            elif effort == "none":
                # vLLM-based OpenAI-compatible servers accept "none" and
                # translate it to enable_thinking=False; _create_chat_completion
                # strips it on rejection and retries once.
                body["reasoning_effort"] = "none"
            elif effort == "max":
                body["reasoning_effort"] = "high"
            elif enabled is True:
                # Preserve explicit opt-in for providers that use the common
                # OpenAI-compatible extension, while keeping the default
                # request free of an unknown provider-specific key.
                body["enable_thinking"] = True
        return disabled

    @staticmethod
    def _is_thinking_parameter_rejection(exc: BaseException) -> bool:
        """Recognize Venice rejecting a thinking transport parameter."""
        message = str(exc).lower()
        return ("disable_thinking" in message or "enable_thinking" in message) and (
            "unrecognized" in message or "unknown" in message
        )

    @staticmethod
    def _is_reasoning_effort_rejection(exc: BaseException) -> bool:
        """Recognize a provider rejecting the optional reasoning_effort field."""
        message = str(exc).lower()
        if "reasoning_effort" not in message:
            return False
        return any(
            marker in message
            for marker in (
                "unrecognized",
                "unknown",
                "unsupported",
                "invalid",
                "bad request",
                "400",
            )
        )

    @staticmethod
    def _is_native_transport_rejection(exc: BaseException) -> bool:
        """Recognize a provider rejecting optional native-tool controls."""
        message = str(exc).lower()
        mentions_control = "tool_choice" in message or "parallel_tool_calls" in message
        return mentions_control and any(
            marker in message
            for marker in (
                "unrecognized",
                "unknown",
                "unsupported",
                "invalid",
                "bad request",
                "400",
            )
        )

    @staticmethod
    def _model_with_thinking_suffix(model: str, disabled: bool) -> str:
        """Append or replace Venice's documented model feature suffix."""
        suffix = f"disable_thinking={'true' if disabled else 'false'}"
        if ":disable_thinking=" in model.lower():
            return re.sub(
                r":disable_thinking=(?:true|false)",
                f":{suffix}",
                model,
                count=1,
                flags=re.IGNORECASE,
            )
        return f"{model}:{suffix}"

    async def _create_chat_completion(
        self,
        client: Any,
        messages: list[dict[str, Any]],
        model: str,
        *,
        stream: bool,
        filtered: dict[str, Any],
        extra_body: dict[str, Any],
        disable_thinking: bool,
    ) -> Any:
        """Create a chat request with a compatibility fallback for Venice.

        The nested ``venice_parameters`` form is the primary wire format. A
        proxy or older OpenAI-compatible wrapper may reject that field even
        though the upstream Venice API supports it. In that case, retry once
        using Venice's documented model suffix, then once without the thinking
        override so a provider option can never take down the message path.
        """
        request_kwargs = dict(filtered)
        request_kwargs["extra_body"] = extra_body or None
        try:
            return await client.chat.completions.create(
                model=model,
                messages=messages,
                stream=stream,
                **request_kwargs,
            )
        except Exception as exc:
            if self._is_native_transport_rejection(exc) and (
                "tool_choice" in filtered or "parallel_tool_calls" in filtered
            ):
                # Some OpenAI-compatible proxies implement ``tools`` but not
                # the newer selection/parallelism controls.  Degrade the
                # optional controls while keeping the actual tool declarations
                # so a compatibility quirk cannot become a user-visible API
                # failure.
                compatibility_kwargs = dict(filtered)
                compatibility_kwargs.pop("parallel_tool_calls", None)
                if "tool_choice" in str(exc).lower():
                    compatibility_kwargs["tool_choice"] = "auto"
                log_warning(
                    "[openai_compat] Provider rejected native-tool transport "
                    "controls; retrying with compatibility settings"
                )
                try:
                    return await client.chat.completions.create(
                        model=model,
                        messages=messages,
                        stream=stream,
                        extra_body=extra_body or None,
                        **compatibility_kwargs,
                    )
                except Exception as compatibility_exc:
                    # Continue into the Venice thinking fallback below when
                    # that is the actual rejected field; otherwise preserve
                    # the provider's original error for useful diagnostics.
                    if not self._is_thinking_parameter_rejection(compatibility_exc):
                        raise
            if (
                self._is_reasoning_effort_rejection(exc)
                and "reasoning_effort" in extra_body
            ):
                # Not every OpenAI-compatible server implements the optional
                # effort field. Drop it once instead of failing the turn; the
                # provider then uses its own default level.
                retry_body = {
                    key: value
                    for key, value in extra_body.items()
                    if key != "reasoning_effort"
                }
                log_warning(
                    "[openai_compat] Provider rejected reasoning_effort; "
                    "retrying once without it"
                )
                return await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    stream=stream,
                    extra_body=retry_body or None,
                    **filtered,
                )
            if not (
                self._is_venice_endpoint()
                and self._is_thinking_parameter_rejection(exc)
            ):
                raise

            fallback_body = {
                key: value
                for key, value in extra_body.items()
                if key != "venice_parameters"
            }
            suffix_model = self._model_with_thinking_suffix(model, disable_thinking)
            log_warning(
                "[openai_compat] Venice rejected the thinking request field; "
                f"retrying model feature suffix for {model}"
            )
            suffix_kwargs = dict(filtered)
            suffix_kwargs["extra_body"] = fallback_body or None
            try:
                return await client.chat.completions.create(
                    model=suffix_model,
                    messages=messages,
                    stream=stream,
                    **suffix_kwargs,
                )
            except Exception as suffix_exc:
                if not self._is_thinking_parameter_rejection(suffix_exc):
                    raise
                log_warning(
                    "[openai_compat] Venice rejected the model thinking suffix; "
                    "retrying once without a thinking override"
                )
                bare_kwargs = dict(filtered)
                bare_kwargs["extra_body"] = fallback_body or None
                return await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    stream=stream,
                    **bare_kwargs,
                )

    @staticmethod
    def _first_choice_or_raise(response: Any) -> Any:
        """Return the first completion choice, or raise a descriptive error.

        Some OpenAI-compatible servers answer HTTP 200 with a body that is not
        a well-formed completion (missing/null/empty ``choices``). Subscripting
        ``None`` there crashed the whole engine call with the opaque
        ``TypeError: 'NoneType' object is not subscriptable``; surface the real
        cause instead. The message deliberately avoids transport/transient
        wording so the bridge does not mistake it for a retryable API error.
        """
        choices = getattr(response, "choices", None) or []
        if not choices:
            preview = repr(response)[:400]
            raise RuntimeError(
                "endpoint returned no completion choices "
                f"(malformed or non-standard response body): {preview}"
            )
        return choices[0]

    async def chat_completion(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        stream: bool = False,
        **kwargs: Any,
    ) -> ChatResponse:
        client = self._get_client()
        request_model = model or "default"
        engine_tag = self._engine_tag()

        # Pull out vendor-extension keys that need to travel via ``extra_body``
        # (the OpenAI SDK rejects unknown root-level kwargs, but accepts extra_body).
        # ``enable_thinking`` is an internal opt-in alias. Venice receives the
        # provider-specific ``venice_parameters.disable_thinking`` envelope;
        # the translation is performed before the OpenAI SDK call.
        extra_body: dict[str, Any] = kwargs.pop("extra_body", {}) or {}
        disable_thinking = self._resolve_disable_thinking(kwargs, extra_body)

        filtered = {
            k: v for k, v in kwargs.items() if k not in ("model", "messages", "stream")
        }
        logged_payload: dict[str, Any] = {"messages": messages}
        logged_payload.update(filtered)
        if extra_body:
            logged_payload["extra_body"] = extra_body

        log_cortex_request(
            engine_tag,
            model=request_model,
            url=self._sdk_base_url(),
            payload=logged_payload,
        )
        _req_start = _time.monotonic()

        try:
            self._last_completion_metadata = {}
            response = await self._create_chat_completion(
                client,
                messages,
                request_model,
                stream=False,
                filtered=filtered,
                extra_body=extra_body,
                disable_thinking=disable_thinking,
            )
            choice = self._first_choice_or_raise(response)
            usage: dict[str, Any] = {}
            if response.usage:
                usage = {
                    "prompt_tokens": response.usage.prompt_tokens or 0,
                    "completion_tokens": response.usage.completion_tokens or 0,
                    "total_tokens": response.usage.total_tokens or 0,
                }
                # Chutes (and other OpenAI-compatible providers) report the
                # cached-prefix discount here.  core/cortex_api_logger.py reads
                # this nested shape for the log line and Langfuse's
                # cache_read_input_tokens, so keep it verbatim.
                details = getattr(response.usage, "prompt_tokens_details", None)
                cached = (
                    details.get("cached_tokens")
                    if isinstance(details, dict)
                    else getattr(details, "cached_tokens", None)
                )
                if cached is not None:
                    usage["prompt_tokens_details"] = {"cached_tokens": int(cached)}
            # Prefer native tool_calls over message content — when a reasoning
            # model emits chain-of-thought before calling a function, its thinking
            # text ends up in `content` while the actual call is in `tool_calls`.
            # Checking tool_calls first avoids returning thinking text as the
            # response and matches the behaviour of Gemini / OpenRouter engines.
            _raw_tool_calls = (
                choice.message.get("tool_calls")
                if isinstance(choice.message, dict)
                else getattr(choice.message, "tool_calls", None)
            )
            self._last_completion_metadata = {
                "native_tool_calls": bool(_raw_tool_calls),
            }
            if _raw_tool_calls:
                content = self._extract_tool_call_actions(choice.message)
            else:
                content = _strip_thinking(self._extract_message_content(choice.message))
            finish_reason = choice.finish_reason or "stop"
            if finish_reason == "tool_calls":
                finish_reason = "tool_call"

            # Capture the model's private reasoning (chain-of-thought) when the
            # provider returns it in ``reasoning_content`` (Venice/DeepSeek with
            # thinking enabled). It is ephemeral (never fed back to the model),
            # but it must still appear in the response log so the operator can
            # see *why* Synth picked an action — the "thoughts missing from the
            # response log" gap. ``content`` stays the exact dispatch payload.
            reasoning = self._extract_message_reasoning(choice.message)
            logged_body: dict[str, Any] | str = content
            if reasoning:
                logged_body = {"reasoning": reasoning, "content": content}

            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=response.model or request_model,
                status=200,
                body=logged_body,
                usage=usage or None,
                elapsed_ms=_elapsed,
            )
            return ChatResponse(
                content=content,
                model=response.model or request_model,
                finish_reason=finish_reason,
                usage=usage,
            )
        except asyncio.CancelledError:
            # Status 499 follows the Gemini adapter's convention: the request was
            # abandoned before the provider answered (a per-message timeout, a
            # superseded background beat, or a shutdown) and the call site must
            # still close its record. Without this branch the abandoned call left
            # a cortex-API REQUEST line with no RESPONSE and a Langfuse trace
            # whose output was NULL with zero observations — indistinguishable
            # from a request that was never made.
            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=request_model,
                status=499,
                error="request cancelled",
                elapsed_ms=_elapsed,
            )
            raise
        except asyncio.TimeoutError:
            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=request_model,
                status=504,
                error="request timed out",
                elapsed_ms=_elapsed,
            )
            raise
        except Exception as exc:
            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=request_model,
                error=str(exc),
                elapsed_ms=_elapsed,
            )
            raise

    async def stream_chat_completion(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        client = self._get_client()
        request_model = model or "default"
        engine_tag = self._engine_tag()
        extra_body: dict[str, Any] = kwargs.pop("extra_body", {}) or {}
        disable_thinking = self._resolve_disable_thinking(kwargs, extra_body)
        filtered = {
            k: v for k, v in kwargs.items() if k not in ("model", "messages", "stream")
        }
        logged_payload: dict[str, Any] = {"messages": messages, "stream": True}
        logged_payload.update(filtered)
        if extra_body:
            logged_payload["extra_body"] = extra_body

        log_cortex_request(
            engine_tag,
            model=request_model,
            url=self._sdk_base_url(),
            payload=logged_payload,
        )
        _req_start = _time.monotonic()
        _accumulated: list[str] = []

        try:
            stream = await self._create_chat_completion(
                client,
                messages,
                request_model,
                stream=True,
                filtered=filtered,
                extra_body=extra_body,
                disable_thinking=disable_thinking,
            )
            async for chunk in stream:
                delta = chunk.choices[0].delta if chunk.choices else None
                if not delta:
                    continue
                content = self._extract_message_content(delta)
                if not content:
                    continue
                _accumulated.append(content)
                yield content
            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=request_model,
                body="".join(_accumulated),
                elapsed_ms=_elapsed,
            )
        except asyncio.CancelledError:
            # See chat_completion: an abandoned stream must still close its
            # cortex-API / Langfuse record instead of leaving an empty trace.
            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=request_model,
                status=499,
                error="request cancelled",
                elapsed_ms=_elapsed,
            )
            raise
        except asyncio.TimeoutError:
            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=request_model,
                status=504,
                error="request timed out",
                elapsed_ms=_elapsed,
            )
            raise
        except Exception as exc:
            _elapsed = (_time.monotonic() - _req_start) * 1000
            log_cortex_response(
                engine_tag,
                model=request_model,
                error=str(exc),
                elapsed_ms=_elapsed,
            )
            raise

    # ------------------------------------------------------------------
    # Models
    # ------------------------------------------------------------------

    def _as_capability_flags(self, capabilities: Any) -> dict[str, bool]:
        """Normalise a declared capability payload to lowercase ``{name: bool}``.

        Only declared BOOLEANS become flags.  Provider capability maps are
        boolean by definition, but the surrounding block they arrive in also
        carries non-boolean metadata (``"quantization": "not-available"``,
        ``"maxImages": 1``); coercing those with ``bool()`` invented flags that
        no consumer understands.  Non-boolean entries are ignored, and a
        capability a provider only describes in prose is left to the
        (bounded) probing fallback.
        """
        if isinstance(capabilities, dict):
            return {
                str(key).lower(): value
                for key, value in capabilities.items()
                if isinstance(key, (str, int, float)) and isinstance(value, bool)
            }
        if isinstance(capabilities, (list, tuple, set)):
            return {
                str(item).lower(): True
                for item in capabilities
                if isinstance(item, (str, int, float))
            }
        if isinstance(capabilities, (str, int, float)):
            return {str(capabilities).lower(): True}
        return {}

    @staticmethod
    def _as_str_list(value: Any) -> list[str]:
        if isinstance(value, (list, tuple, set)):
            return [str(item).lower() for item in value if item is not None]
        if isinstance(value, str) and value:
            return [value.lower()]
        return []

    def _normalize_capabilities(self, *sources: Any) -> dict[str, bool]:
        """Union every declared capability source and fold known aliases.

        Providers nest the same facts in different places (a flat
        ``capabilities`` map on the model entry, or a provider-specific block
        such as ``model_spec.capabilities``).  Every source is normalised and
        merged with true-wins semantics, the vendor's own flag names are kept
        verbatim, and any flag the alias table maps onto a SyntH subsystem also
        sets that subsystem flag.
        """
        flags: dict[str, bool] = {}
        for source in sources:
            for name, declared in self._as_capability_flags(source).items():
                flags[name] = flags.get(name, False) or declared

        for declared, subsystem in _CAPABILITY_ALIASES.items():
            if flags.get(declared):
                flags[subsystem] = True
        return flags

    def _parse_model_entry(self, entry: Any) -> ModelInfo:
        # Some OpenAI-compatible endpoints return dict-like entries, others
        # return SDK model objects. Support both.
        if isinstance(entry, dict):
            entry_id = str(entry.get("id", "") or "")
            spec = entry.get("model_spec")
            spec = spec if isinstance(spec, dict) else {}
            capabilities = self._normalize_capabilities(
                entry.get("capabilities"), spec.get("capabilities")
            )
            # Chutes declares TEE availability as a top-level boolean on the
            # /v1/models entry (``confidential_compute: true``).  Keep that
            # declared boolean so the E2E startup check can filter on it rather
            # than on a ``-TEE`` name suffix.  Non-boolean/absent values add no
            # flag; a declared false one is preserved as false.
            for source in (entry, spec):
                declared = source.get("confidential_compute")
                if isinstance(declared, bool):
                    capabilities["confidential_compute"] = declared
                    break
            return ModelInfo(
                id=entry_id,
                name=str(entry.get("name") or spec.get("name") or entry_id or ""),
                owned_by=str(entry.get("owned_by", "")),
                capabilities=capabilities,
                model_type=str(
                    entry.get("type")
                    or entry.get("model_type")
                    or spec.get("model_type")
                    or ""
                ),
                input_modalities=self._as_str_list(
                    entry.get("input_modalities") or spec.get("input_modalities")
                ),
                output_modalities=self._as_str_list(
                    entry.get("output_modalities") or spec.get("output_modalities")
                ),
            )
        entry_id = getattr(entry, "id", "") or ""
        return ModelInfo(
            id=str(entry_id),
            name=str(getattr(entry, "name", entry_id) or entry_id or ""),
            owned_by=str(getattr(entry, "owned_by", "") or ""),
            capabilities=self._normalize_capabilities(
                getattr(entry, "capabilities", None)
            ),
            model_type=str(getattr(entry, "model_type", "") or ""),
            input_modalities=self._as_str_list(
                getattr(entry, "input_modalities", None)
            ),
            output_modalities=self._as_str_list(
                getattr(entry, "output_modalities", None)
            ),
        )

    def _supports_vision_capability(self, model: ModelInfo) -> bool:
        # Duck-typed on purpose: SDK model objects reach this helper too, so the
        # optional fields are read defensively.
        capabilities = getattr(model, "capabilities", None) or {}
        if not capabilities:
            return False
        keys = {key.lower() for key in capabilities.keys()}
        if any(
            keyword in keys
            for keyword in ("vision", "image", "images", "multimodal", "visual")
        ):
            return True
        if capabilities.get("vision") or capabilities.get("image"):
            return True
        return False

    @staticmethod
    def _supports_cortex_capability(model: ModelInfo) -> bool:
        """Return True when the model can serve a chat/cortex request.

        Structural only (declared ``cortex`` capability, ``model_type == 'llm'``
        or a text output modality) — never keyword matching on the model name,
        so it stays correct across providers and languages. Endpoints that emit
        no such metadata (plain OpenAI ``/models``) leave everything falsy, in
        which case the caller falls back to the first available model.

        Duck-typed: SDK model objects that expose only ``id`` must not raise.
        """
        capabilities = getattr(model, "capabilities", None) or {}
        if capabilities.get("cortex"):
            return True
        if (getattr(model, "model_type", "") or "").lower() == "llm":
            return True
        if "text" in {
            m.lower() for m in (getattr(model, "output_modalities", None) or [])
        }:
            return True
        return False

    async def _resolve_probe_model(
        self,
        *,
        models: list[ModelInfo] | None = None,
        prefer_vision: bool = False,
        prefer_cortex: bool = False,
    ) -> str | None:
        model_infos = models
        if model_infos is None:
            try:
                model_infos = await self.list_models()
            except Exception:
                return None

        if prefer_vision:
            for model in model_infos:
                if model.id and self._supports_vision_capability(model):
                    return model.id

        # Prefer a chat-capable model for the cortex ping. Endpoints like
        # Harmony list non-chat models first (e.g. an audio-conversion model),
        # and sending one of those as the ping ``model`` yields a misleading
        # "model_not_found" error (Harmony returns HTTP 404 for that).
        if prefer_cortex:
            for model in model_infos:
                if model.id and self._supports_cortex_capability(model):
                    return model.id

        for model in model_infos:
            if model.id:
                return model.id

        return None

    def _resolve_http_url(self, path: str) -> str:
        parsed = urlparse(self._base_url)
        base_path = parsed.path.rstrip("/")
        joined_path = (
            f"{base_path}/{path.lstrip('/')}" if base_path else f"/{path.lstrip('/')}"
        )
        return urlunparse(parsed._replace(path=joined_path))

    @staticmethod
    def _extract_message_reasoning(message: Any) -> str:
        """Return the model's private reasoning text (``reasoning_content``).

        Reasoning models (Venice/DeepSeek with thinking enabled) emit chain-of-
        thought in ``reasoning_content``, separate from ``content``/``tool_calls``.
        This text is logged for observability and never returned to the model.
        """
        if isinstance(message, dict):
            return str(message.get("reasoning_content") or "").strip()
        return str(getattr(message, "reasoning_content", "") or "").strip()

    @staticmethod
    def _extract_message_content(message: Any) -> str:
        if isinstance(message, dict):
            content = message.get("content", "") or ""
            if content:
                return str(content)
            return str(message.get("reasoning_content", "") or "")

        content = getattr(message, "content", None)
        if content:
            return str(content)
        return str(getattr(message, "reasoning_content", "") or "")

    def _http_model_paths(self) -> list[str]:
        parsed = urlparse(self._base_url)
        if parsed.path.rstrip("/").endswith("/v1"):
            return ["/models"]
        return ["/v1/models", "/models"]

    def _http_tts_paths(self) -> list[str]:
        parsed = urlparse(self._base_url)
        if parsed.path.rstrip("/").endswith("/v1"):
            return ["/audio/speech"]
        return ["/v1/audio/speech", "/audio/speech"]

    def _http_stt_paths(self) -> list[str]:
        parsed = urlparse(self._base_url)
        if parsed.path.rstrip("/").endswith("/v1"):
            return ["/audio/transcriptions"]
        return ["/v1/audio/transcriptions", "/audio/transcriptions"]

    async def _list_models_via_http(self) -> list[ModelInfo] | None:
        """Fetch the model listing over HTTP.

        Returns ``None`` when the endpoint never answered at all (DNS failure,
        connection refused, timeout) and ``[]`` when it answered but offers no
        usable listing. Callers must keep the two apart: the probe decides whether
        an endpoint is healthy from this result, so collapsing them lets a host
        that cannot be reached look like a working engine.
        """
        import aiohttp

        effective_timeout = float(self._timeout or 300.0)
        answered = False

        def _parse_list(data: Any) -> list[ModelInfo]:
            if data is None:
                return []
            parsed = []
            for m in data:
                try:
                    parsed_model = self._parse_model_entry(m)
                    if parsed_model.id:
                        parsed.append(parsed_model)
                except Exception as exc:
                    log_warning(f"[openai_compat] skipping invalid model entry: {exc}")
            return parsed

        for path in self._http_model_paths():
            url = self._resolve_http_url(path)
            log_info(f"[probe] list_models → GET {url}")
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        url,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        timeout=aiohttp.ClientTimeout(
                            total=effective_timeout,
                            connect=effective_timeout,
                            sock_connect=effective_timeout,
                            sock_read=effective_timeout,
                        ),
                    ) as resp:
                        # Reaching this point means an HTTP response arrived, however
                        # unusable it turns out to be: the endpoint is reachable. Only
                        # an exception below means it never answered at all.
                        answered = True
                        if resp.status != 200:
                            log_warning(
                                f"[openai_compat] GET {url} returned HTTP {resp.status}"
                            )
                            continue
                        response_data = await resp.json()
                        if isinstance(response_data, dict):
                            response_data = response_data.get("data", [])
                        if isinstance(response_data, list):
                            return _parse_list(response_data)
                        return []
            except Exception as exc:
                log_warning(
                    f"[openai_compat] list_models HTTP fallback failed (url={url}): {repr(exc)}"
                )
        return [] if answered else None

    async def list_models(self) -> list[ModelInfo]:
        models = await self._list_models_via_http()
        if models is None:
            # The endpoint never answered. Do not invent a model here: the probe reads
            # a non-empty listing as evidence that the endpoint is alive, so a
            # placeholder hatched on a connection error made an unreachable host
            # report as a successfully probed engine while every real call failed.
            return []
        # Fallback for endpoints that don't expose a /models list (or return empty):
        # return a sensible default so the probe can still test connectivity via ping_test.
        # This allows Zen LLM Engine and similar proxies to be probed successfully even
        # when their model list is temporarily unavailable or empty.
        if not models:
            return [ModelInfo(id="default", name="Default Model")]
        return models

    # ------------------------------------------------------------------
    # TTS
    # ------------------------------------------------------------------

    async def generate_tts(
        self,
        text: str,
        voice: str | None = None,
        **kwargs: Any,
    ) -> bytes | None:
        """Try to generate TTS via the /audio/speech endpoint.

        Returns ``None`` if the endpoint does not support it.
        """
        import aiohttp

        payload = {
            "model": kwargs.get("model", "tts-1"),
            "input": text,
            "voice": voice or "alloy",
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}

        for path in self._http_tts_paths():
            url = self._resolve_http_url(path)
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        url,
                        json=payload,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=60),
                    ) as resp:
                        if resp.status == 200:
                            return await resp.read()
                        log_debug(
                            f"[openai_compat] TTS {url} returned {resp.status} – not supported"
                        )
            except Exception as exc:
                log_debug(f"[openai_compat] TTS request failed ({url}): {exc}")
        return None

    # ------------------------------------------------------------------
    # STT
    # ------------------------------------------------------------------

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        mime_type: str | None = None,
        **kwargs: Any,
    ) -> str | None:
        """Try transcription via the /audio/transcriptions endpoint.

        Returns ``None`` if the endpoint does not support it.
        """
        import aiohttp

        engine_tag = self._engine_tag()
        stt_model = kwargs.get("model", "whisper-1")
        headers = {"Authorization": f"Bearer {self._api_key}"}
        ext = "wav"
        if mime_type:
            ext = mime_type.split("/")[-1].split(";")[0].strip() or "wav"

        data = aiohttp.FormData()
        data.add_field(
            "file",
            audio_bytes,
            filename=f"audio.{ext}",
            content_type=mime_type or "audio/wav",
        )
        data.add_field("model", stt_model)

        log_cortex_request(
            engine_tag,
            model=stt_model,
            payload={
                "task": "transcribe_audio",
                "mime_type": mime_type or "audio/wav",
                "audio_size": f"{len(audio_bytes)} bytes",
            },
        )
        _req_start = _time.monotonic()

        for path in self._http_stt_paths():
            url = self._resolve_http_url(path)
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        url,
                        data=data,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=120),
                    ) as resp:
                        if resp.status == 200:
                            result = await resp.json()
                            text = result.get("text", "")
                            _elapsed = (_time.monotonic() - _req_start) * 1000
                            log_cortex_response(
                                engine_tag,
                                model=stt_model,
                                status=200,
                                body=text,
                                elapsed_ms=_elapsed,
                            )
                            return text
                        log_debug(
                            f"[openai_compat] STT {url} returned {resp.status} – not supported"
                        )
            except Exception as exc:
                log_debug(f"[openai_compat] STT request failed ({url}): {exc}")
        _elapsed = (_time.monotonic() - _req_start) * 1000
        log_cortex_response(
            engine_tag,
            model=stt_model,
            error="No STT endpoint responded successfully",
            elapsed_ms=_elapsed,
        )
        return None

    # ------------------------------------------------------------------
    # Vision (Iris) – OpenAI vision message format
    # ------------------------------------------------------------------

    # Max base64-encoded image payload we allow in a vision request body.
    # Harmony AI (and similar) reject bodies larger than ~1 MB; base64 inflates
    # raw bytes by ~4/3, so a raw budget of 700 KB keeps the encoded payload
    # (plus JSON/prompt overhead) comfortably under 1 MB.
    _VISION_MAX_RAW_IMAGE_BYTES = 700_000

    @classmethod
    def _shrink_image_for_request(
        cls, image_bytes: bytes, mime_type: str
    ) -> tuple[bytes, str]:
        """Downscale / re-compress an image so its request body stays small.

        Returns the (possibly re-encoded) image bytes and the resulting MIME
        type. Falls back to the original bytes if the image is already small
        enough or if Pillow is unavailable / decoding fails.
        """
        if (
            len(image_bytes) <= cls._VISION_MAX_RAW_IMAGE_BYTES
            and mime_type != "image/webp"
        ):
            return image_bytes, mime_type

        try:
            import io

            from PIL import Image

            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", None)
        except Exception:
            log_warning(
                "[openai_compat] image is large "
                f"({len(image_bytes)} bytes) but Pillow is unavailable; "
                "sending without downscaling"
            )
            return image_bytes, mime_type

        try:
            img = Image.open(io.BytesIO(image_bytes))
            img.load()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")

            if mime_type == "image/webp":
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85, optimize=True)
                data = buf.getvalue()
                log_info(
                    "[openai_compat] converted WebP image to JPEG "
                    f"({len(image_bytes)} -> {len(data)} bytes)"
                )
                return data, "image/jpeg"

            # Iteratively shrink the longest side and/or lower JPEG quality
            # until the encoded payload fits the raw budget.
            max_side = max(img.size)
            for target_side in (1568, 1280, 1024, 768, 512):
                if max_side > target_side:
                    scale = target_side / max_side
                    new_size = (
                        max(1, int(img.width * scale)),
                        max(1, int(img.height * scale)),
                    )
                    candidate = img.resize(new_size, resample)
                else:
                    candidate = img

                for quality in (85, 70, 55):
                    buf = io.BytesIO()
                    candidate.save(buf, format="JPEG", quality=quality, optimize=True)
                    data = buf.getvalue()
                    if len(data) <= cls._VISION_MAX_RAW_IMAGE_BYTES:
                        log_info(
                            "[openai_compat] downscaled vision image "
                            f"{len(image_bytes)} -> {len(data)} bytes "
                            f"(side={target_side}, q={quality})"
                        )
                        return data, "image/jpeg"

            # Could not get under budget; return the smallest attempt.
            log_warning(
                "[openai_compat] could not shrink vision image under "
                f"{cls._VISION_MAX_RAW_IMAGE_BYTES} bytes; "
                f"sending best effort {len(data)} bytes"
            )
            return data, "image/jpeg"
        except Exception as exc:
            log_warning(f"[openai_compat] image downscale failed: {exc}")
            return image_bytes, mime_type

    async def describe_image(
        self,
        image_bytes: bytes,
        mime_type: str | None = None,
        prompt: str | None = None,
        **kwargs: Any,
    ) -> str | None:
        """Describe *image_bytes* using the OpenAI vision message format.

        Sends a chat completion request with the image embedded as a base64
        ``image_url`` content part, compatible with GPT-4o, LLaVA, Qwen-VL
        and other vision-capable OpenAI-compatible endpoints.

        Returns ``None`` if the request fails or the endpoint does not support
        vision.
        """
        import base64

        import aiohttp

        engine_tag = self._engine_tag()
        effective_mime = mime_type or "image/jpeg"

        # Many vision endpoints (e.g. Harmony AI) reject requests whose body
        # exceeds ~1 MB with "request body too large". A real photo can easily
        # be 900 KB+, which becomes ~1.2 MB once base64-encoded, so downscale /
        # re-compress oversized images before embedding them as a data URL.
        image_bytes, effective_mime = self._shrink_image_for_request(
            image_bytes, effective_mime
        )

        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{effective_mime};base64,{b64}"
        effective_prompt = prompt or "Describe this image in detail."
        vision_model = kwargs.get("model", "default")
        vision_timeout = float(kwargs.pop("vision_timeout", self._timeout or 600.0))

        # Disable chain-of-thought thinking for vision calls unless explicitly
        # requested. The adapter translates the internal opt-in alias to
        # Venice's nested provider-specific request envelope.
        extra_body: dict[str, Any] = kwargs.pop("extra_body", {}) or {}
        self._resolve_disable_thinking(kwargs, extra_body)

        # Gemma 4 (and most vision-capable models) attend better when the image
        # comes before the text prompt rather than after it.
        messages: list[dict[str, Any]] = [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url},
                    },
                    {"type": "text", "text": effective_prompt},
                ],
            }
        ]

        payload: dict[str, Any] = {
            "model": vision_model,
            "messages": messages,
            "max_tokens": kwargs.get("max_tokens", 1024),
            "stream": False,
        }
        payload.update(extra_body)

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        # Vision calls use only /chat/completions endpoints — generic /chat
        # fallbacks (e.g. /v1/chat) are non-standard and can return empty content.
        vision_urls = [u for u in self._http_chat_urls() if u.endswith("completions")]
        if not vision_urls:
            vision_urls = self._http_chat_urls()

        log_cortex_request(
            engine_tag,
            model=vision_model,
            url=vision_urls[0] if vision_urls else "",
            payload={
                "task": "describe_image",
                "mime_type": effective_mime,
                "image_size": f"{len(image_bytes)} bytes",
                "prompt": effective_prompt,
            },
        )
        _req_start = _time.monotonic()
        # Collect a per-url error for each failed candidate so a trailing
        # 404 from a non-existent fallback URL does not mask a meaningful
        # error (e.g. HTTP 400 "request body too large") from the real one.
        url_errors: list[str] = []

        try:
            async with aiohttp.ClientSession() as session:
                for chat_url in vision_urls:
                    try:
                        async with session.post(
                            chat_url,
                            json=payload,
                            headers=headers,
                            timeout=aiohttp.ClientTimeout(total=vision_timeout),
                        ) as resp:
                            if resp.status != 200:
                                body = await resp.text()
                                url_errors.append(
                                    f"{chat_url} -> HTTP {resp.status}: {body[:200]}"
                                )
                                continue

                            result = await resp.json()
                            message = result.get("choices", [{}])[0].get("message", {})
                            description = self._extract_message_content(message) or None
                            _elapsed = (_time.monotonic() - _req_start) * 1000
                            log_cortex_response(
                                engine_tag,
                                model=vision_model,
                                status=200,
                                body=description,
                                elapsed_ms=_elapsed,
                            )
                            return description
                    except Exception as exc:
                        url_errors.append(f"{chat_url} -> {exc}")
                        continue
        except Exception as exc:
            url_errors.append(str(exc))

        last_error = (
            "; ".join(url_errors)
            if url_errors
            else "No vision endpoint responded successfully"
        )
        _elapsed = (_time.monotonic() - _req_start) * 1000
        log_cortex_response(
            engine_tag,
            model=vision_model,
            error=last_error,
            elapsed_ms=_elapsed,
        )
        if url_errors:
            log_warning(f"[openai_compat] describe_image failed: {last_error}")
        return None

    async def _probe_vision_support(
        self,
        *,
        model: str | None = None,
        models: list[ModelInfo] | None = None,
    ) -> bool:
        import base64

        import aiohttp

        # A lightweight standard OpenAI-style image probe. If the endpoint supports
        # vision in the chat completion path, this request should succeed.
        tiny_png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
            b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00"
            b"\x00\x0cIDAT\x08\xdbc\xf8\x0f\x00\x01\x05\x01\x02\x9a\x9b"
            b"\x0c\x1d\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        data_url = f"data:image/png;base64,{base64.b64encode(tiny_png).decode('ascii')}"
        prompt = "Describe this image in detail."
        payload = {
            "model": model
            or await self._resolve_probe_model(models=models, prefer_vision=True)
            or "default",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_url}},
                    ],
                }
            ],
            "max_tokens": 10,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with aiohttp.ClientSession() as session:
                for chat_url in self._http_chat_urls():
                    try:
                        async with session.post(
                            chat_url,
                            json=payload,
                            headers=headers,
                            timeout=aiohttp.ClientTimeout(total=15),
                        ) as resp:
                            if resp.status == 200:
                                return True
                    except Exception:
                        continue
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------
    # Probe / health
    # ------------------------------------------------------------------

    async def health_check(self) -> bool:
        import aiohttp

        for path in self._http_model_paths():
            url = self._resolve_http_url(path)
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        url,
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        if resp.status < 500:
                            return True
            except Exception:
                continue
        return False

    async def ping_test(
        self,
        model: str | None = None,
        timeout: float | None = None,
        models: list[ModelInfo] | None = None,
    ) -> tuple[bool, str]:
        """Send a minimal chat 'ping' to verify cortex connectivity.

        Posts a single ``ping`` user message directly via aiohttp (no SDK
        auth flow, no SyntH prompt).  Returns ``(True, reply_text)`` on
        success, ``(False, error_str)`` on failure.

        ``models`` is an optional pre-fetched model list (supplied by
        ``probe_endpoint``) so validating the requested model does not cost
        another model-listing round trip on a slow provider.

        Two-phase timeout strategy:
                - TCP connect uses the effective probe timeout (explicit ``timeout``
                    when provided, otherwise the adapter's configured timeout).
                - Body read uses the same effective timeout (soft): if the server already
          returned HTTP 200 but the model is still generating (e.g. thinking/
          reasoning models like Qwen3.5), a body-read timeout is treated as a
          *reachability success* — ``(True, '')`` — rather than a failure.
          This prevents slow models from being silently excluded from the
          cortex registry after a probe.
        """
        import aiohttp

        effective_timeout = float(
            timeout if timeout is not None else (self._timeout or 30.0)
        )
        # The cortex ping must run against a chat-capable model. An explicit
        # ``model`` (e.g. the endpoint's configured ``default_model``) may be a
        # media-only model such as an audio-conversion one, which providers like
        # Harmony reject at the chat endpoint. If the supplied model is not
        # cortex-capable, resolve a chat-capable one instead so the cortex probe
        # reflects real chat connectivity rather than an unrelated model error.
        request_model = model
        model_infos: list[ModelInfo] | None = models
        if request_model and model_infos is None:
            # One listing, reused for both the capability check and the
            # cortex-capable fallback below: asking /models twice per ping
            # doubled the cost on providers whose catalogue endpoint is slow.
            try:
                model_infos = await self.list_models()
            except Exception:
                model_infos = []
        if request_model:
            supplied = next(
                (m for m in (model_infos or []) if m.id == request_model),
                None,
            )
            if supplied is not None and not self._supports_cortex_capability(supplied):
                request_model = None
        if not request_model:
            request_model = (
                await self._resolve_probe_model(models=model_infos, prefer_cortex=True)
                or "default"
            )
        payload: dict[str, Any] = {
            "model": request_model,
            "messages": [{"role": "user", "content": "ping"}],
            "stream": False,
            "max_tokens": 16,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        last_err = ""
        try:
            async with aiohttp.ClientSession() as session:
                for chat_url in self._http_chat_urls():
                    log_info(
                        f"[probe] ping_test → POST {chat_url} model={payload['model']}"
                    )
                    try:
                        async with session.post(
                            chat_url,
                            json=payload,
                            headers=headers,
                            timeout=aiohttp.ClientTimeout(
                                total=effective_timeout,
                                connect=effective_timeout,
                                sock_connect=effective_timeout,
                                sock_read=effective_timeout,
                            ),
                        ) as resp:
                            if resp.status >= 400:
                                body = await resp.text()
                                last_err = f"HTTP {resp.status}: {body[:200]}"
                                log_debug(
                                    f"[openai_compat] ping_test {chat_url} failed: {last_err}"
                                )
                                # A structured 503 (JSON body) means the endpoint is
                                # reachable and correctly parsed the request — the model
                                # is just temporarily at capacity.  Treat as success.
                                if resp.status == 503 and body.lstrip().startswith("{"):
                                    log_debug(
                                        f"[openai_compat] ping_test {chat_url}: "
                                        f"structured 503 — endpoint reachable, model at capacity"
                                    )
                                    return True, ""
                                # 401/403 mean the chat path EXISTS and the endpoint is
                                # reachable — the request was rejected for auth reasons
                                # (missing/expired/invalid API key), not a wrong path.
                                # Stop iterating so we surface the real auth error instead
                                # of falling through to non-existent paths and reporting a
                                # misleading 404.
                                if resp.status in (401, 403):
                                    log_warning(
                                        f"[openai_compat] ping_test {chat_url}: "
                                        f"HTTP {resp.status} — endpoint reachable but "
                                        f"authentication failed (check API key)"
                                    )
                                    return False, last_err
                                # A 404 whose body is a structured JSON error means
                                # the chat path EXISTS and the request was parsed —
                                # the model just wasn't found (some providers, e.g.
                                # Harmony, use 404 for "model_not_found"). Stop here
                                # so we surface the real model error instead of
                                # falling through to other paths and masking it.
                                if resp.status == 404 and body.lstrip().startswith("{"):
                                    log_warning(
                                        f"[openai_compat] ping_test {chat_url}: "
                                        f"HTTP 404 with structured body — endpoint "
                                        f"reachable but model '{payload['model']}' "
                                        f"was rejected: {body[:200]}"
                                    )
                                    return False, last_err
                                continue
                            try:
                                data = await resp.json()
                                message = data.get("choices", [{}])[0].get(
                                    "message", {}
                                )
                                reply = self._extract_message_content(message)
                                log_debug(
                                    f"[openai_compat] ping_test OK — reply: {reply!r}"
                                )
                                return True, reply
                            except Exception as body_exc:
                                log_warning(
                                    f"[openai_compat] ping_test: HTTP 200 but body read timed out "
                                    f"(slow/thinking model?) — treating as reachable. "
                                    f"detail: {body_exc}"
                                )
                                return True, ""
                    except Exception as exc:
                        last_err = repr(exc)
                        continue
        except Exception as exc:
            last_err = repr(exc)

        err = last_err or "No reachable chat endpoint"
        log_warning(f"[openai_compat] ping_test failed: {err}")
        return False, err

    async def probe_capabilities(
        self, models: list[ModelInfo] | None = None
    ) -> dict[str, bool]:
        """Detect Vox / Auris / vision support.

        Note: ``cortex`` is intentionally left ``False`` here.  The caller
        (``probe_endpoint``) sets it based on the result of
        ``adapter.ping_test()``, which provides a more reliable signal than
        the ``/models`` listing.

        ``models`` is an optional pre-fetched model list: when supplied (the
        probe path always supplies it) the endpoint's model listing is not
        queried again.
        """
        capabilities: dict[str, bool] = {
            "cortex": False,
            "vox": False,
            "auris": False,
            "live": False,
            "vision": False,
        }

        import aiohttp

        # --- Vision: read declared model capability metadata first ---
        if models is None:
            try:
                models = await self.list_models()
            except Exception:
                models = []

        for m in models:
            if self._supports_vision_capability(m):
                capabilities["vision"] = True
                break

        if not capabilities["vision"]:
            # Fallback for endpoints that declare nothing: post an image to a
            # few candidate models. Bounded by BOTH the attempt count and a
            # wall-clock budget — a large catalogue must not turn one probe run
            # into minutes of sequential 15 s requests.
            probed_model_ids: set[str] = set()
            budget_deadline = _time.monotonic() + _VISION_PROBE_BUDGET_SECONDS
            for m in models:
                if len(probed_model_ids) >= _VISION_PROBE_LIMIT:
                    break
                if _time.monotonic() >= budget_deadline:
                    log_info(
                        "[probe] vision probe budget "
                        f"({_VISION_PROBE_BUDGET_SECONDS:.0f}s) exhausted after "
                        f"{len(probed_model_ids)} model(s) — stopping"
                    )
                    break
                if not m.id or m.id in probed_model_ids:
                    continue
                probed_model_ids.add(m.id)
                try:
                    if await self._probe_vision_support(model=m.id):
                        capabilities["vision"] = True
                        break
                except Exception:
                    continue

        if not capabilities["vision"] and not models:
            try:
                capabilities["vision"] = await self._probe_vision_support()
            except Exception:
                pass

        # --- Vox: probe /audio/speech with a tiny payload ---
        for path in self._http_tts_paths():
            url = self._resolve_http_url(path)
            log_info(f"[probe] vox (TTS) → POST {url}")
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        url,
                        json={"model": "tts-1", "input": "test", "voice": "alloy"},
                        headers={"Authorization": f"Bearer {self._api_key}"},
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        capabilities["vox"] = resp.status == 200
                        if resp.status == 200:
                            break
            except Exception:
                continue

        # --- Auris: probe /audio/transcriptions with empty form ---
        try:
            import io

            data = aiohttp.FormData()
            data.add_field(
                "file",
                io.BytesIO(b""),
                filename="probe.wav",
                content_type="audio/wav",
            )
            data.add_field("model", "whisper-1")
            for path in self._http_stt_paths():
                url = self._resolve_http_url(path)
                log_info(f"[probe] auris (STT) → POST {url}")
                try:
                    async with aiohttp.ClientSession() as session:
                        async with session.post(
                            url,
                            data=data,
                            headers={"Authorization": f"Bearer {self._api_key}"},
                            timeout=aiohttp.ClientTimeout(total=10),
                        ) as resp:
                            # Any non-404 status means the path exists (empty file may return 400)
                            capabilities["auris"] = resp.status != 404
                            if capabilities["auris"]:
                                break
                except Exception:
                    continue
        except Exception:
            pass

        return capabilities
