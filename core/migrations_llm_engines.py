"""The five legacy LLM engines become external endpoints, with their settings.

``engines/external_engines`` (anthropic, gemini_api, openapi, openrouter, xai_grok) is being
retired: the endpoint system serves the same providers. A synth that was set up the old way
holds the provider's API key (and a few options) in plain ``config`` rows and names the engine
in its cortex settings (``BASE_CORTEX`` and the like). This creates, for every legacy engine
that was **configured**, an endpoint **with the engine's own name**, so nothing that names the
engine has to be rewritten, and carries the options over as ``extra_config``.

It runs once (``LEGACY_LLM_ENGINES_MIGRATED``), so an endpoint the operator deletes later is
not brought back. The old rows are left in place. ``OPENROUTER_MODEL_ROUTES`` is not carried:
a model per scope is what the scope settings and ``scope_model_override`` do for every
endpoint; a non-empty value is reported in the log.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from core.logging_utils import log_info, log_warning

MARKER = "LEGACY_LLM_ENGINES_MIGRATED"


@dataclass
class EndpointPlan:
    name: str
    label: str
    protocol: str
    base_url: str
    api_key: str
    default_model: str
    extra_config: dict[str, Any] = field(default_factory=dict)
    subsystem_map: dict[str, bool] = field(default_factory=dict)


def _text(values: Mapping[str, str], key: str) -> str:
    return str(values.get(key, "") or "").strip()


def _flag(values: Mapping[str, str], key: str) -> bool | None:
    raw = _text(values, key).lower()
    if not raw:
        return None
    return raw in ("1", "true", "yes", "on")


def _number(values: Mapping[str, str], key: str) -> float | None:
    try:
        return float(_text(values, key))
    except ValueError:
        return None


def _json_object(values: Mapping[str, str], key: str) -> dict[str, str]:
    try:
        raw = json.loads(_text(values, key) or "{}")
    except ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if k and v is not None}


#: Every setting the plans read. ``values`` may hold more; only these matter.
KEYS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_DEFAULT_MODEL",
    "ANTHROPIC_MAX_TOKENS",
    "GEMINI_API_KEY",
    "GEMINI_API_BASE_URL",
    "GEMINI_MODEL",
    "GEMINI_SEARCH_GROUNDING",
    "OPENAPI_BASE_URL",
    "OPENAPI_API_KEY",
    "OPENAPI_DEFAULT_MODEL",
    "OPENAPI_TIMEOUT",
    "OPENAPI_MAX_RETRIES",
    "OPENAPI_CUSTOM_HEADERS",
    "OPENAPI_SUPPORTS_TOOLS",
    "OPENAPI_DEFAULT_MAX_TOKENS",
    "OPENROUTER_API_KEY",
    "OPENROUTER_BASE_URL",
    "OPENROUTER_DEFAULT_MODEL",
    "OPENROUTER_DISABLE_TOOLS",
    "OPENROUTER_SITE_URL",
    "OPENROUTER_APP_NAME",
    "OPENROUTER_MODEL_ROUTES",
    "XAI_API_KEY",
    "XAI_BASE_URL",
    "XAI_DEFAULT_MODEL",
    "XAI_MAX_TOKENS",
)


def plan_endpoints(values: Mapping[str, str]) -> list[EndpointPlan]:
    """The endpoints to create for the legacy engines that were configured in ``values``."""
    plans: list[EndpointPlan] = []

    def keep_number(extra: dict[str, Any], name: str, key: str, whole: bool) -> None:
        number = _number(values, key)
        if number is not None and number > 0:
            extra[name] = int(number) if whole else number

    key = _text(values, "ANTHROPIC_API_KEY")
    if key:
        extra: dict[str, Any] = {}
        keep_number(extra, "max_tokens", "ANTHROPIC_MAX_TOKENS", True)
        plans.append(
            EndpointPlan(
                "anthropic",
                "Anthropic",
                "anthropic",
                _text(values, "ANTHROPIC_BASE_URL") or "https://api.anthropic.com",
                key,
                _text(values, "ANTHROPIC_DEFAULT_MODEL"),
                extra,
                {"cortex": True},
            )
        )

    key = _text(values, "GEMINI_API_KEY")
    if key:
        extra = {}
        if _flag(values, "GEMINI_SEARCH_GROUNDING"):
            extra["search_grounding"] = True
        plans.append(
            EndpointPlan(
                "gemini_api",
                "Google Gemini",
                "gemini",
                _text(values, "GEMINI_API_BASE_URL")
                or "https://generativelanguage.googleapis.com",
                key,
                _text(values, "GEMINI_MODEL"),
                extra,
                # The old engine also transcribed speech (its Auris adapter).
                {"cortex": True, "auris": True},
            )
        )

    base, key = _text(values, "OPENAPI_BASE_URL"), _text(values, "OPENAPI_API_KEY")
    if base:  # a local server may need no key, but it always needs an address
        extra = {}
        keep_number(extra, "timeout", "OPENAPI_TIMEOUT", False)
        keep_number(extra, "retry_attempts", "OPENAPI_MAX_RETRIES", True)
        keep_number(extra, "max_tokens", "OPENAPI_DEFAULT_MAX_TOKENS", True)
        headers = _json_object(values, "OPENAPI_CUSTOM_HEADERS")
        if headers:
            extra["headers"] = headers
        if _flag(values, "OPENAPI_SUPPORTS_TOOLS") is False:
            extra["disable_tools"] = True
        plans.append(
            EndpointPlan(
                "openapi",
                "OpenAPI-compatible",
                "openai",
                base,
                key,
                _text(values, "OPENAPI_DEFAULT_MODEL"),
                extra,
                {"cortex": True},
            )
        )

    key = _text(values, "OPENROUTER_API_KEY")
    if key:
        extra = {}
        if _flag(values, "OPENROUTER_DISABLE_TOOLS"):
            extra["disable_tools"] = True
        headers = {
            name: _text(values, source)
            for name, source in (
                ("HTTP-Referer", "OPENROUTER_SITE_URL"),
                ("X-Title", "OPENROUTER_APP_NAME"),
            )
            if _text(values, source)
        }
        if headers:
            extra["headers"] = headers
        plans.append(
            EndpointPlan(
                "openrouter",
                "OpenRouter",
                "openai",
                _text(values, "OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1",
                key,
                _text(values, "OPENROUTER_DEFAULT_MODEL"),
                extra,
                {"cortex": True},
            )
        )

    key = _text(values, "XAI_API_KEY")
    if key:
        extra = {}
        keep_number(extra, "max_tokens", "XAI_MAX_TOKENS", True)
        plans.append(
            EndpointPlan(
                "xai_grok",
                "xAI Grok",
                "openai",
                _text(values, "XAI_BASE_URL") or "https://api.x.ai/v1",
                key,
                _text(values, "XAI_DEFAULT_MODEL"),
                extra,
                {"cortex": True},
            )
        )
    return plans


def dropped_routes(values: Mapping[str, str]) -> bool:
    """Whether ``OPENROUTER_MODEL_ROUTES`` holds anything (it is not carried over)."""
    return _text(values, "OPENROUTER_MODEL_ROUTES") not in ("", "{}", "null")


async def _read_values(cur: Any) -> dict[str, str]:
    marks = ", ".join(["%s"] * (len(KEYS) + 1))
    await cur.execute(
        f"SELECT config_key, value FROM config WHERE config_key IN ({marks})",
        (*KEYS, MARKER),
    )
    found: dict[str, str] = {}
    for row in await cur.fetchall():
        k, v = (row["config_key"], row["value"]) if isinstance(row, dict) else row
        found[str(k)] = "" if v is None else str(v)
    # The environment wins over the table, as it does for the engines' own settings.
    for key in KEYS:
        if os.environ.get(key):
            found[key] = os.environ[key]
    return found


async def migrate_legacy_llm_engines() -> None:
    """Create the endpoints, once. Idempotent and best-effort."""
    from core.db import get_conn_ctx
    from core.external_endpoints.registry import get_external_endpoint_registry

    async with get_conn_ctx() as conn:
        async with conn.cursor() as cur:
            try:
                values = await _read_values(cur)
            except Exception as exc:  # noqa: BLE001 - no config table yet: nothing to do
                log_warning(
                    f"[migrations] Cannot read the legacy engine settings: {exc}"
                )
                return
    if values.get(MARKER):
        return
    registry = get_external_endpoint_registry()
    made: list[str] = []
    for plan in plan_endpoints(values):
        if await registry.get_endpoint_by_name(plan.name) is not None:
            continue
        endpoint = await registry.add_endpoint(
            plan.name,
            plan.base_url,
            plan.protocol,
            plan.api_key,
            plan.label,
            plan.extra_config,
            plan.subsystem_map,
        )
        if plan.default_model:
            # Not ``set_default_model``: that also rewrites the model of every scope that
            # names the engine, and those scopes already say what they want.
            async with get_conn_ctx() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        "UPDATE external_endpoints SET default_model = %s WHERE id = %s",
                        (plan.default_model, endpoint.id),
                    )
                try:
                    await conn.commit()
                except Exception:  # noqa: BLE001
                    pass
        made.append(plan.name)
    if dropped_routes(values):
        log_warning(
            "[migrations] OPENROUTER_MODEL_ROUTES is not carried over: set the model of "
            "each scope in the scope settings instead"
        )
    async with get_conn_ctx() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM config WHERE config_key = %s", (MARKER,))
            await cur.execute(
                "INSERT INTO config (config_key, value) VALUES (%s, %s)", (MARKER, "1")
            )
        try:
            await conn.commit()
        except Exception:  # noqa: BLE001
            pass
    if made:
        log_info(
            "[migrations] Legacy LLM engines are endpoints now: " + ", ".join(made)
        )
