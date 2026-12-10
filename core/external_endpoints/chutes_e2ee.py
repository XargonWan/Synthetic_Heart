# core/external_endpoints/chutes_e2ee.py
"""Chutes provider constants, E2E capability and model guardrails.

The B17 dev profile uses a *direct* Chutes account rather than a router: one
counterparty sees the prompt, no provider is chosen by price or health behind
the operator's back, and there is no data-licensing clause.  This module keeps
the decisions that must not drift:

* the pinned model id and the base URLs,
* the ``chutes_e2ee`` opt-in and the ``pinned_model`` extra-config keys,
* the guardrails that keep an E2E request away from aggregate/failover aliases
  and from models that are not served by a confidential-compute (TEE) chute,
* construction of the official ``chutes-e2ee`` httpx transport.

Nothing here reads an API key from source: keys arrive from the environment or
from the encrypted ``external_endpoints.api_key_enc`` column.
"""

from __future__ import annotations

from typing import Any, Iterable
from urllib.parse import urlparse

PROVIDER_ID = "chutes"
DISPLAY_NAME = "Chutes (TEE)"

# Wire endpoints.  ``llm.chutes.ai`` is the OpenAI-compatible inference gateway;
# ``api.chutes.ai`` is the management API used by the E2E transport and for TEE
# evidence.  The research proxy is deliberately NOT an allowed base URL: it is
# cheaper because it records prompts and responses for research.
DEFAULT_BASE_URL = "https://llm.chutes.ai/v1"
MANAGEMENT_BASE_URL = "https://api.chutes.ai"
RESEARCH_PROXY_HOST = "research-data-opt-in-proxy.chutes.ai"
_CHUTES_HOSTS = frozenset({"llm.chutes.ai", "api.chutes.ai"})

# Pinned exactly.  Never send ``default``, ``default:latency`` or any
# comma-separated failover alias: the platform may select a Standard Model
# served by a third party.  If failover is ever required, use only other ids
# whose ``confidential_compute`` is true.
PINNED_MODEL = "dealignai/DeepSeek-V4.1-Flash-1017-UNCENSORED-TEE"
CHUTE_ID = "a32a5431-77d3-5cf2-96d6-0b30b48f9a40"

# ``extra_config`` keys set by providers/chutes.json and editable in the WebUI.
E2EE_CONFIG_KEY = "chutes_e2ee"
PINNED_MODEL_CONFIG_KEY = "pinned_model"

# Declared boolean on a model entry from ``GET /v1/models``.  The E2E startup
# check filters on this boolean, NOT on the ``-TEE`` name suffix.
CONFIDENTIAL_COMPUTE_FLAG = "confidential_compute"

# Published rates (USD per 1M tokens), kept here so cost reports have one source.
RATES_PER_MILLION = {
    "input": 0.25,
    "cached_input": 0.025,
    "output": 1.07,
}

_PACKAGE_HINT = (
    "Chutes E2E could not load its 'chutes-e2ee' transport. It is a declared "
    "project dependency installed by `uv run` / `uv sync`; run `uv sync --frozen` "
    "to repair the venv. chutes-e2ee 0.1.0 requires pqcrypto<1 (0.4.0): "
    "pqcrypto 1.0.0 removed the pqcrypto.kem.ml_kem_768 API it imports. "
    "Turn off the end-to-end encryption toggle to use the plain path."
)


def is_chutes_endpoint(
    base_url: str = "", *, name: str = "", extra_config: dict[str, Any] | None = None
) -> bool:
    """Return whether an endpoint is a Chutes endpoint.

    Detection is by declared ``provider_id``, known host or endpoint name, never
    by a keyword in a model id: proxies and self-hosted gateways must not inherit
    Chutes-specific behaviour by accident.
    """
    extra = extra_config or {}
    if str(extra.get("provider_id") or "").lower() == PROVIDER_ID:
        return True
    host = (urlparse(str(base_url or "")).hostname or "").lower()
    if host in _CHUTES_HOSTS or host == RESEARCH_PROXY_HOST:
        return True
    return str(name or "").strip().lower().startswith(PROVIDER_ID)


def is_research_proxy(base_url: str) -> bool:
    """Return whether *base_url* points at the prompt-recording research proxy."""
    host = (urlparse(str(base_url or "")).hostname or "").lower()
    return host == RESEARCH_PROXY_HOST


def e2ee_enabled(extra_config: dict[str, Any] | None) -> bool:
    """Return the ``chutes_e2ee`` toggle as a bool.

    The wizard and the structured engine-config editor both write real
    booleans, but values saved by hand (or older rows) may be strings.
    """
    value = (extra_config or {}).get(E2EE_CONFIG_KEY)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def pinned_model(extra_config: dict[str, Any] | None) -> str | None:
    """Return the configured pinned model id, if any."""
    raw = (extra_config or {}).get(PINNED_MODEL_CONFIG_KEY)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def is_failover_alias(model: str | None) -> bool:
    """Return whether *model* is an aggregate/failover alias or empty.

    Chutes may route ``default``, ``default:latency`` and comma-separated
    failover lists to a Standard Model run by a third party.  Under E2E that
    would send the ciphertext to an unattested instance, so all of them are
    rejected.
    """
    value = str(model or "").strip()
    if not value or "," in value:
        return True
    lowered = value.lower()
    return lowered == "default" or lowered.startswith("default:")


def _confidential_flag(entry: Any) -> bool:
    """Return whether one model entry declares ``confidential_compute: true``.

    Accepts both the persisted ``ModelInfo.to_dict()`` shape (``capabilities``)
    and a raw ``/v1/models`` entry (top-level flag or ``model_spec``).  Only an
    actual boolean ``true`` counts; a ``-TEE`` suffix in the name never does.
    """
    if not isinstance(entry, dict):
        return False
    candidates: list[dict[str, Any]] = [entry]
    capabilities = entry.get("capabilities")
    if isinstance(capabilities, dict):
        candidates.append(capabilities)
    spec = entry.get("model_spec")
    if isinstance(spec, dict):
        candidates.append(spec)
        if isinstance(spec.get("capabilities"), dict):
            candidates.append(spec["capabilities"])
    for source in candidates:
        if source.get(CONFIDENTIAL_COMPUTE_FLAG) is True:
            return True
    return False


def tee_model_ids(models_metadata: Iterable[Any] | None) -> list[str]:
    """Return ids of models that declare confidential compute, in listing order."""
    result: list[str] = []
    for entry in models_metadata or []:
        if not isinstance(entry, dict):
            continue
        model_id = str(entry.get("id") or "").strip()
        if model_id and _confidential_flag(entry):
            result.append(model_id)
    return result


def validate_e2ee_model(
    model: str | None, models_metadata: Iterable[Any] | None = None
) -> str:
    """Fail closed before an encrypted request leaves the process.

    Raises ``ValueError`` when *model* is an alias, when no probed model
    declares ``confidential_compute`` (the startup check has not run yet), or
    when the model is not in that TEE set.
    """
    value = str(model or "").strip()
    if is_failover_alias(value):
        raise ValueError(
            "Chutes E2E refuses an empty/default/failover model alias: "
            "the platform may route it to a Standard Model served by a third party."
        )
    tee_ids = tee_model_ids(models_metadata)
    if not tee_ids:
        raise ValueError(
            "Chutes E2E requires the GET /v1/models startup check to report at "
            f"least one model with {CONFIDENTIAL_COMPUTE_FLAG}=true; re-probe the "
            "endpoint before enabling end-to-end encryption."
        )
    if value not in tee_ids:
        raise ValueError(
            f"Chutes E2E refuses model '{value}': /v1/models does not declare "
            f"{CONFIDENTIAL_COMPUTE_FLAG}=true for it."
        )
    return value


def e2ee_transport_available() -> bool:
    """Return whether the ``chutes-e2ee`` transport really imports.

    A bare ``find_spec`` is not enough: the module can be present while a
    transitive dependency (pqcrypto, its compiled .pyd) is broken or missing.
    An actual import is the same check ``build_async_e2ee_transport`` makes.
    """
    import importlib

    try:
        importlib.import_module("chutes_e2ee")
        return True
    except Exception:
        return False


def build_async_e2ee_transport(api_key: str, api_base: str | None = None) -> Any:
    """Build the official async httpx transport for ``/e2e/invoke``.

    ``AsyncChutesE2EETransport`` rewrites chat requests to ``POST /e2e/invoke``
    with ML-KEM-768 + HKDF-SHA256 + ChaCha20-Poly1305 and decrypts responses,
    so the OpenAI SDK sees an ordinary completion.  Caveat: the shipped
    transport does not verify the TEE quote by default.  Real attestation needs
    ``GET https://api.chutes.ai/chutes/<chute_id>/evidence?nonce=<64 hex chars>``
    with Bearer auth and DCAP validation; parsed evidence is not a passed
    verification.

    ``api_base`` overrides the package's discovery base (0.1.0 defaults to
    ``https://api.chutes.dev``). An endpoint can set
    ``extra_config.chutes_e2ee_api_base`` if its network reaches a different
    management host; discovery calls ``<api_base>/v1/models`` and
    ``<api_base>/e2e/instances/<chute_id>``, and invocations go to
    ``<api_base>/e2e/invoke``.
    """
    try:
        from chutes_e2ee import AsyncChutesE2EETransport
    except ImportError as exc:
        raise RuntimeError(_PACKAGE_HINT) from exc
    if api_base:
        return AsyncChutesE2EETransport(api_key=api_key, api_base=api_base)
    return AsyncChutesE2EETransport(api_key=api_key)


def validate_endpoint_config(
    *,
    base_url: str,
    extra_config: dict[str, Any] | None,
    models_metadata: Iterable[Any] | None = None,
    require_package: bool = True,
) -> None:
    """Validate a Chutes endpoint's persisted config before building an adapter.

    Called by ``get_adapter_for_endpoint`` on every probe and registry sync.
    Raises ``ValueError`` (surfaced by the probe as a readable failure) rather
    than silently falling back to a plaintext or third-party route.
    """
    extra = extra_config or {}
    if is_research_proxy(base_url):
        raise ValueError(
            "The Chutes research-data-opt-in-proxy records prompts and responses "
            "for research; it is not an allowed base URL."
        )
    pin = pinned_model(extra)
    if pin and is_failover_alias(pin):
        raise ValueError(
            "Chutes endpoints must pin an exact model id, not a default/failover alias."
        )
    if not e2ee_enabled(extra):
        return
    if require_package and not e2ee_transport_available():
        raise ValueError(_PACKAGE_HINT)
    # Only enforce the TEE declaration once a model listing has been probed.
    # On the very first probe there is no metadata yet; that probe supplies it.
    if pin and tee_model_ids(models_metadata):
        validate_e2ee_model(pin, models_metadata)
