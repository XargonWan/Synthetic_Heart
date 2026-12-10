# core/external_endpoints/adapters/chutes_e2ee_adapter.py
"""End-to-end encrypted Chutes adapter.

Subclasses :class:`OpenAICompatAdapter` so the flat OpenAI-compatible request
body, tool handling, reasoning extraction and usage logging stay identical.  The
difference is the HTTP layer: ``AsyncOpenAI`` is constructed with the official
``AsyncChutesE2EETransport``, which rewrites requests to ``POST /e2e/invoke``
and decrypts responses (see ``core/external_endpoints/chutes_e2ee.py``).

Every path that carries a prompt goes through that SDK client.  The generic
adapter's ``describe_image`` and ``ping_test`` use raw ``aiohttp`` POSTs; using
those here would silently send the prompt in plaintext with the toggle on, so
both are overridden to go through ``chat_completion`` instead.

E2E is opt-in per endpoint (``extra_config.chutes_e2ee``) and only works on
models with ``confidential_compute: true`` in ``GET /v1/models``.  The model
guardrail fails closed: no ``default``/failover alias and no model outside the
probed TEE set.
"""

from __future__ import annotations

import base64
from typing import Any, AsyncIterator

import httpx

from core.external_endpoints import chutes_e2ee
from core.external_endpoints.adapters.base import ModelInfo
from core.external_endpoints.adapters.openai_compat import OpenAICompatAdapter
from core.logging_utils import log_info, log_warning


def _is_bad_request(exc: BaseException) -> bool:
    """Recognize a 400 from an OpenAI SDK error without importing the SDK."""
    status = getattr(exc, "status_code", None)
    if status == 400:
        return True
    text = str(exc).lower()
    return "400" in text and ("bad request" in text or "invalid" in text)


class ChutesE2EEAdapter(OpenAICompatAdapter):
    """OpenAI-compatible Chutes adapter with client-side E2E encryption."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        timeout: float = 60.0,
        *,
        models_metadata: list[dict[str, Any]] | None = None,
        pinned_model: str | None = None,
        e2ee_api_base: str | None = None,
        e2ee_catalogue_base: str | None = None,
    ) -> None:
        super().__init__(base_url=base_url, api_key=api_key, timeout=timeout)
        self._provider_tag = "chutes_e2ee"
        self._models_metadata = list(models_metadata or [])
        self._pinned_model = pinned_model
        self._e2ee_api_base = e2ee_api_base
        self._e2ee_catalogue_base = e2ee_catalogue_base

    # ------------------------------------------------------------------
    # Encrypted HTTP client
    # ------------------------------------------------------------------

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                from openai import AsyncOpenAI
            except ImportError as exc:  # pragma: no cover - base dependency
                raise RuntimeError("[chutes_e2ee] The 'openai' package is required.") from exc

            transport = chutes_e2ee.build_async_e2ee_transport(
                self._api_key,
                api_base=self._e2ee_api_base,
                catalogue_base=self._e2ee_catalogue_base,
            )
            http_client = httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(self._timeout or 300.0),
            )
            self._client = AsyncOpenAI(
                base_url=self._sdk_base_url(),
                api_key=self._api_key,
                timeout=self._timeout,
                http_client=http_client,
            )
        return self._client

    # ------------------------------------------------------------------
    # Guardrails
    # ------------------------------------------------------------------

    def _assert_e2ee_model(self, model: str | None) -> str:
        """Validate *model* against the probed TEE listing before any request."""
        chosen = str(model or "").strip() or self._pinned_model or ""
        return chutes_e2ee.validate_e2ee_model(chosen, self._models_metadata)

    async def chat_completion(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        stream: bool = False,
        **kwargs: Any,
    ) -> Any:
        request_model = self._assert_e2ee_model(model)
        return await super().chat_completion(
            messages, model=request_model, stream=stream, **kwargs
        )

    async def stream_chat_completion(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        request_model = self._assert_e2ee_model(model)
        async for chunk in super().stream_chat_completion(
            messages, model=request_model, **kwargs
        ):
            yield chunk

    # ------------------------------------------------------------------
    # Vision: OpenAI-style user message over the encrypted SDK path
    # ------------------------------------------------------------------

    async def describe_image(
        self,
        image_bytes: bytes,
        mime_type: str | None = None,
        prompt: str | None = None,
        **kwargs: Any,
    ) -> str | None:
        """Describe an image with the text part first, over the E2E path.

        Two image shapes are documented for Chutes: a data URI (usual OpenAI
        shape) and a bare base64 string.  Try the data URI first and retry with
        bare base64 when the gateway answers 400.  Text stays first in both.
        """
        from core.cortex_api_logger import log_cortex_response

        effective_mime = mime_type or "image/jpeg"
        image_bytes, effective_mime = self._shrink_image_for_request(
            image_bytes, effective_mime
        )
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{effective_mime};base64,{b64}"
        effective_prompt = prompt or "Describe this image in detail."
        try:
            vision_model = self._assert_e2ee_model(kwargs.get("model"))
        except ValueError as exc:
            log_warning(f"[chutes_e2ee] describe_image blocked: {exc}")
            return None

        shapes = [("data URI", data_url), ("bare base64", b64)]
        last_error = ""
        for shape_name, url in shapes:
            messages: list[dict[str, Any]] = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": effective_prompt},
                        {"type": "image_url", "image_url": {"url": url}},
                    ],
                }
            ]
            try:
                response = await super().chat_completion(
                    messages,
                    model=vision_model,
                    max_tokens=kwargs.get("max_tokens", 1024),
                )
                return response.content or None
            except Exception as exc:
                last_error = repr(exc)
                if shape_name == "data URI" and _is_bad_request(exc):
                    log_warning(
                        "[chutes_e2ee] Chutes rejected the image data URI "
                        "(HTTP 400); retrying with bare base64"
                    )
                    continue
                break

        log_warning(f"[chutes_e2ee] describe_image failed: {last_error}")
        log_cortex_response(
            self._engine_tag(),
            model=vision_model,
            error=last_error or "vision request failed",
        )
        return None

    # ------------------------------------------------------------------
    # Probe: keep the ping and capability detection on the encrypted path
    # ------------------------------------------------------------------

    async def probe_capabilities(
        self, models: list[ModelInfo] | None = None
    ) -> dict[str, bool]:
        """Derive capability flags from the declared model metadata only.

        The generic adapter's fallback probes POST an image, a TTS "test" string
        and an STT form over raw ``aiohttp``.  Those are real prompts and would
        bypass the encrypted transport with the toggle on, so an E2E endpoint
        never runs them.  ``cortex`` is left to ``ping_test`` (also encrypted).
        """
        if models is None:
            try:
                models = await self.list_models()
            except Exception:
                models = []
        capabilities = {
            "cortex": False,
            "vox": False,
            "auris": False,
            "live": False,
            "vision": False,
        }
        for model in models or []:
            if self._supports_vision_capability(model):
                capabilities["vision"] = True
                break
        return capabilities

    async def ping_test(
        self,
        model: str | None = None,
        timeout: float | None = None,
        models: list[ModelInfo] | None = None,
    ) -> tuple[bool, str]:
        """Send the cortex ping through the encrypted SDK client."""
        try:
            request_model = self._assert_e2ee_model(
                model
                or self._pinned_model
                or await self._resolve_probe_model(models=models, prefer_cortex=True)
            )
            log_info(f"[probe] ping_test → E2E chat model={request_model}")
            response = await super().chat_completion(
                [{"role": "user", "content": "ping"}],
                model=request_model,
                max_tokens=16,
            )
            return True, response.content
        except Exception as exc:
            reason = repr(exc)
            log_warning(f"[chutes_e2ee] ping_test failed: {reason}")
            return False, reason
