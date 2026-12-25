"""Chutes provider wiring, E2E capability and guardrails.

All HTTP is mocked. No test uses, prints or commits an API key: the fake key
below is a fixed placeholder asserted only for header shape, never logged.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from core.external_endpoints import chutes_e2ee
from core.external_endpoints.adapters.chutes_e2ee_adapter import ChutesE2EEAdapter
from core.external_endpoints.adapters.openai_compat import OpenAICompatAdapter
from core.external_endpoints.model_choice import select_default_model
from core.external_endpoints.models import EndpointProtocol, ExternalEndpoint
from core.external_endpoints.preset_registry import load_presets
from core.external_endpoints.probe import get_adapter_for_endpoint

FAKE_KEY = "test-placeholder-not-a-key"
ROOT = Path(__file__).resolve().parent.parent

TEE_METADATA = [
    {
        "id": chutes_e2ee.PINNED_MODEL,
        "capabilities": {"cortex": True, "confidential_compute": True},
    },
    {
        "id": "some-org/Standard-Model",
        "capabilities": {"cortex": True, "confidential_compute": False},
    },
]


def _endpoint(**overrides: Any) -> ExternalEndpoint:
    base: dict[str, Any] = dict(
        id=1,
        name="Chutes",
        display_label="Chutes (TEE)",
        protocol=EndpointProtocol.OPENAI,
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key_enc=None,
        enabled=True,
        capabilities={},
        subsystem_map={"cortex": True, "vision": True},
        available_models=[],
        default_model=None,
        probe_status="never",
        last_probe_at=None,
        extra_config={
            "provider_id": "chutes",
            "pinned_model": chutes_e2ee.PINNED_MODEL,
            "chutes_e2ee": False,
        },
        models_metadata=[],
    )
    base.update(overrides)
    return ExternalEndpoint(**base)


class FakeUsage:
    def __init__(self, cached: int | None = None) -> None:
        self.prompt_tokens = 80
        self.completion_tokens = 12
        self.total_tokens = 92
        if cached is not None:
            self.prompt_tokens_details = types.SimpleNamespace(cached_tokens=cached)


class FakeResponse:
    def __init__(self, content: str = "hello", cached: int | None = None) -> None:
        self.model = chutes_e2ee.PINNED_MODEL
        self.usage = FakeUsage(cached)
        self.choices = [
            types.SimpleNamespace(
                message={"role": "assistant", "content": content},
                finish_reason="stop",
            )
        ]


class FakeCompletions:
    def __init__(self, owner: "FakeSDKClient") -> None:
        self.owner = owner

    async def create(self, **kwargs: Any) -> FakeResponse:
        self.owner.calls.append(kwargs)
        error = self.owner.errors.pop(0) if self.owner.errors else None
        if error is not None:
            raise error
        return FakeResponse(cached=self.owner.cached)


class FakeSDKClient:
    def __init__(self, cached: int | None = None, errors: list[BaseException] | None = None):
        self.calls: list[dict[str, Any]] = []
        self.cached = cached
        self.errors = list(errors or [])
        self.chat = types.SimpleNamespace(completions=FakeCompletions(self))


class BadRequest(Exception):
    status_code = 400

    def __init__(self) -> None:
        super().__init__("Error code: 400 - Bad Request (invalid image_url)")


# ---------------------------------------------------------------------------
# Config / preset surface
# ---------------------------------------------------------------------------


def test_env_var_defaults_and_no_key_in_source() -> None:
    from core.config_manager import config_registry

    import core.config  # noqa: F401  -- registers the CHUTES_* definitions

    defs = config_registry._definitions
    assert str(defs["CHUTES_API_KEY"].default) == ""
    assert defs["CHUTES_API_KEY"].sensitive is True
    assert defs["CHUTES_API_KEY"].hidden is True
    assert defs["CHUTES_API_KEY"].readonly is True
    assert str(defs["CHUTES_MODEL"].default) == chutes_e2ee.PINNED_MODEL
    assert str(defs["CHUTES_BASE_URL"].default) == chutes_e2ee.DEFAULT_BASE_URL

    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "CHUTES_API_KEY=" in env_example
    assert "CHUTES_MODEL=dealignai/DeepSeek-V4.1-Flash-1214-UNCENSORED-TEE" in env_example
    assert "CHUTES_BASE_URL=https://llm.chutes.ai/v1" in env_example
    # Empty placeholder in .env.example; no key material anywhere in the repo.
    assert "CHUTES_API_KEY=\n" in env_example.replace("\r\n", "\n")
    import re

    for path in (ROOT / "providers/chutes.json", ROOT / "core/external_endpoints/chutes_e2ee.py"):
        # A placeholder like "cpk_…" is fine; a real key is not.
        assert re.search(r"cpk_[A-Za-z0-9_-]{8,}", path.read_text(encoding="utf-8")) is None


def test_chutes_preset_is_exposed_to_the_webui_wizard_and_venice_remains() -> None:
    presets = load_presets(ROOT / "providers")
    by_id = {p["provider_id"]: p for p in presets}
    assert "chutes" in by_id
    assert "venice" in by_id  # rollback stays one config change away
    chutes = by_id["chutes"]
    assert chutes["base_url"] == chutes_e2ee.DEFAULT_BASE_URL
    assert chutes["protocol"] == "openai"
    assert chutes["requires_api_key"] is True
    assert chutes["default_capabilities"]["cortex"] is True
    assert chutes["default_capabilities"]["vision"] is True
    fields = {f["key"]: f for f in chutes["extra_fields"]}
    assert fields["chutes_e2ee"]["type"] == "toggle"
    assert fields["chutes_e2ee"]["default"] is False
    assert fields["pinned_model"]["default"] == chutes_e2ee.PINNED_MODEL
    assert chutes["extra_config"]["pinned_model"] == chutes_e2ee.PINNED_MODEL


def test_webui_js_renders_the_e2ee_toggle_and_chutes_icon() -> None:
    engines_js = (ROOT / "res/synth_webui/js/engines.js").read_text(encoding="utf-8")
    main_js = (ROOT / "res/synth_webui/js/main.js").read_text(encoding="utf-8")
    provider_icons_js = (ROOT / "res/synth_webui/js/provider-icons.js").read_text(
        encoding="utf-8"
    )
    assert "spec.type === 'toggle'" in engines_js
    assert "SynthProviderIcons" in engines_js
    assert "chutes: [" in provider_icons_js
    assert "cfg-bool-chutes-e2ee" in main_js
    assert "'chutes_e2ee'" in main_js


# ---------------------------------------------------------------------------
# Provider selection / adapter wiring
# ---------------------------------------------------------------------------


def test_plain_chutes_endpoint_uses_openai_compat_labelled_chutes() -> None:
    adapter = get_adapter_for_endpoint(_endpoint(), api_key=FAKE_KEY)
    assert isinstance(adapter, OpenAICompatAdapter)
    assert not isinstance(adapter, ChutesE2EEAdapter)
    assert adapter._provider_tag == "chutes"
    assert adapter._engine_tag() == "chutes:default"


def test_e2ee_toggle_selects_the_encrypted_adapter(monkeypatch) -> None:
    # The optional package is not installed in the test venv; pretend it is.
    monkeypatch.setattr(chutes_e2ee, "e2ee_transport_available", lambda: True)
    adapter = get_adapter_for_endpoint(
        _endpoint(
            extra_config={
                "provider_id": "chutes",
                "pinned_model": chutes_e2ee.PINNED_MODEL,
                "chutes_e2ee": True,
            },
            models_metadata=TEE_METADATA,
        ),
        api_key=FAKE_KEY,
    )
    assert isinstance(adapter, ChutesE2EEAdapter)
    assert adapter._provider_tag == "chutes_e2ee"
    assert adapter._pinned_model == chutes_e2ee.PINNED_MODEL


def test_e2ee_without_the_optional_package_fails_loudly(monkeypatch) -> None:
    monkeypatch.setattr(chutes_e2ee, "e2ee_transport_available", lambda: False)
    with pytest.raises(ValueError, match="chutes-e2ee"):
        get_adapter_for_endpoint(
            _endpoint(
                extra_config={"provider_id": "chutes", "chutes_e2ee": True},
                models_metadata=TEE_METADATA,
            ),
            api_key=FAKE_KEY,
        )


def test_e2ee_client_uses_the_official_async_transport(monkeypatch) -> None:
    built: list[dict[str, Any]] = []

    class FakeTransport:
        def __init__(self, api_key: str, api_base: str | None = None) -> None:
            built.append({"api_key": api_key, "api_base": api_base})

    fake_module = types.ModuleType("chutes_e2ee")
    fake_module.AsyncChutesE2EETransport = FakeTransport
    monkeypatch.setitem(sys.modules, "chutes_e2ee", fake_module)

    adapter = ChutesE2EEAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key=FAKE_KEY,
        models_metadata=TEE_METADATA,
    )
    client = adapter._get_client()
    assert built == [{"api_key": FAKE_KEY, "api_base": chutes_e2ee.E2EE_API_BASE}]
    assert client is adapter._client
    # The SDK points at the plain /v1 URL; the transport rewrites to /e2e/invoke.
    assert str(adapter._sdk_base_url()) == chutes_e2ee.DEFAULT_BASE_URL


def test_wizard_payload_activates_the_encrypted_adapter(monkeypatch) -> None:
    """The exact extra_config the WebUI wizard sends when the toggle is on."""
    monkeypatch.setattr(chutes_e2ee, "e2ee_transport_available", lambda: True)
    preset = next(p for p in load_presets(ROOT / "providers") if p["provider_id"] == "chutes")
    payload_extra = {**preset["extra_config"], "provider_id": preset["provider_id"]}
    # collectExtraFields() writes a real boolean for a "toggle" field.
    for field in preset["extra_fields"]:
        if field["type"] == "toggle":
            payload_extra[field["key"]] = True
    adapter = get_adapter_for_endpoint(
        _endpoint(extra_config=payload_extra, models_metadata=TEE_METADATA),
        api_key=FAKE_KEY,
    )
    assert isinstance(adapter, ChutesE2EEAdapter)
    assert adapter._pinned_model == chutes_e2ee.PINNED_MODEL


def test_e2ee_api_base_override_reaches_the_adapter(monkeypatch) -> None:
    monkeypatch.setattr(chutes_e2ee, "e2ee_transport_available", lambda: True)
    adapter = get_adapter_for_endpoint(
        _endpoint(
            extra_config={
                "provider_id": "chutes",
                "pinned_model": chutes_e2ee.PINNED_MODEL,
                "chutes_e2ee": True,
                "chutes_e2ee_api_base": "https://api.chutes.ai",
            },
            models_metadata=TEE_METADATA,
        ),
        api_key=FAKE_KEY,
    )
    assert isinstance(adapter, ChutesE2EEAdapter)
    assert adapter._e2ee_api_base == "https://api.chutes.ai"

    built: list[dict[str, Any]] = []

    class FakeTransport:
        def __init__(self, api_key: str, api_base: str | None = None) -> None:
            built.append({"api_key": api_key, "api_base": api_base})

    fake_module = types.ModuleType("chutes_e2ee")
    fake_module.AsyncChutesE2EETransport = FakeTransport
    monkeypatch.setitem(sys.modules, "chutes_e2ee", fake_module)
    chutes_e2ee.build_async_e2ee_transport(FAKE_KEY, api_base="https://api.chutes.ai")
    assert built == [{"api_key": FAKE_KEY, "api_base": "https://api.chutes.ai"}]


def test_e2ee_transport_splits_catalogue_from_invoke_base(monkeypatch) -> None:
    """0.1.0's single api_base cannot serve both /v1/models and /e2e/... ."""
    built: list[dict[str, Any]] = []

    class FakeDiscovery:
        def __init__(self) -> None:
            self._auth_headers = {"Authorization": "Bearer test"}
            self._model_map: dict[str, str] = {}
            self._model_map_loaded_at = 0.0
            self._MODEL_MAP_TTL = 300

    class FakeTransport:
        def __init__(self, api_key: str, api_base: str | None = None) -> None:
            self._api_key = api_key
            self._api_base = api_base
            self._discovery = FakeDiscovery()
            built.append({"api_key": api_key, "api_base": api_base})

    fake_module = types.ModuleType("chutes_e2ee")
    fake_module.AsyncChutesE2EETransport = FakeTransport
    monkeypatch.setitem(sys.modules, "chutes_e2ee", fake_module)

    transport = chutes_e2ee.build_async_e2ee_transport(FAKE_KEY)
    assert built == [{"api_key": FAKE_KEY, "api_base": chutes_e2ee.E2EE_API_BASE}]
    assert transport._api_base == "https://api.chutes.ai"

    requested: list[str] = []

    class FakeCatalogueClient:
        async def get(self, url: str, **kwargs: Any) -> Any:
            requested.append(url)

            class Resp:
                def raise_for_status(self) -> None:
                    return None

                def json(self) -> dict[str, Any]:
                    return {
                        "data": [
                            {"id": "org/TEE", "chute_id": "chute-1"},
                            {"id": "org/no-chute"},
                        ]
                    }

            return Resp()

    async def exercise() -> None:
        await transport._discovery._maybe_refresh_model_map_async(FakeCatalogueClient())
        assert requested == ["https://llm.chutes.ai/v1/models"]
        assert transport._discovery._model_map == {"org/TEE": "chute-1"}

    import asyncio

    asyncio.run(exercise())


def test_research_proxy_is_refused() -> None:
    with pytest.raises(ValueError, match="research"):
        get_adapter_for_endpoint(
            _endpoint(base_url="https://research-data-opt-in-proxy.chutes.ai/v1"),
            api_key=FAKE_KEY,
        )


# ---------------------------------------------------------------------------
# Request shape, usage logging, vision
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_shape_is_flat_with_exact_model_and_bearer_auth() -> None:
    adapter = OpenAICompatAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key=FAKE_KEY,
        provider_tag="chutes",
    )
    fake = FakeSDKClient(cached=40)
    adapter._client = fake
    response = await adapter.chat_completion(
        [{"role": "user", "content": "hi"}],
        model=chutes_e2ee.PINNED_MODEL,
        max_tokens=1024,
        temperature=0.7,
    )
    call = fake.calls[0]
    assert call["model"] == chutes_e2ee.PINNED_MODEL
    assert call["max_tokens"] == 1024
    assert call["temperature"] == 0.7
    assert "input_args" not in call and "args" not in call
    assert call["messages"] == [{"role": "user", "content": "hi"}]
    # Auth header is supplied by the SDK from api_key; assert the adapter kept it.
    assert adapter._api_key == FAKE_KEY
    assert adapter._engine_tag().startswith("chutes:")
    assert response.content == "hello"


@pytest.mark.asyncio
async def test_cached_tokens_are_captured_in_usage() -> None:
    adapter = OpenAICompatAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL, api_key=FAKE_KEY, provider_tag="chutes"
    )
    adapter._client = FakeSDKClient(cached=40)
    response = await adapter.chat_completion(
        [{"role": "user", "content": "hi"}], model=chutes_e2ee.PINNED_MODEL
    )
    assert response.usage["prompt_tokens_details"] == {"cached_tokens": 40}
    assert response.usage["total_tokens"] == 92


@pytest.mark.asyncio
async def test_e2ee_vision_data_uri_then_bare_base64_fallback() -> None:
    adapter = ChutesE2EEAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key=FAKE_KEY,
        models_metadata=TEE_METADATA,
        pinned_model=chutes_e2ee.PINNED_MODEL,
    )
    fake = FakeSDKClient(errors=[BadRequest()])
    adapter._client = fake
    description = await adapter.describe_image(
        b"\x89PNG\r\n\x1a\nsmall", mime_type="image/png", prompt="What is in this?"
    )
    assert description == "hello"
    assert len(fake.calls) == 2
    first, second = (c["messages"][0]["content"] for c in fake.calls)
    assert first[0]["type"] == "text" and first[0]["text"] == "What is in this?"
    assert first[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert second[0]["type"] == "text"
    assert not second[1]["image_url"]["url"].startswith("data:")
    assert all(c["model"] == chutes_e2ee.PINNED_MODEL for c in fake.calls)


@pytest.mark.asyncio
async def test_e2ee_capability_probe_never_uses_plaintext_http(monkeypatch) -> None:
    adapter = ChutesE2EEAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key=FAKE_KEY,
        models_metadata=TEE_METADATA,
    )
    from core.external_endpoints.adapters.base import ModelInfo

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("raw HTTP capability probe must not run under E2E")

    monkeypatch.setattr(adapter, "_probe_vision_support", forbidden)
    models = [
        ModelInfo(
            id=chutes_e2ee.PINNED_MODEL,
            name="TEE",
            capabilities={"cortex": True, "vision": True, "confidential_compute": True},
        )
    ]
    caps = await adapter.probe_capabilities(models=models)
    assert caps["vision"] is True
    assert caps["cortex"] is False  # decided by the encrypted ping
    assert caps["vox"] is False and caps["auris"] is False


@pytest.mark.asyncio
async def test_e2ee_chat_payload_carries_the_thinking_switch() -> None:
    """The E2E payload must still disable thinking after encryption."""
    adapter = ChutesE2EEAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key=FAKE_KEY,
        models_metadata=TEE_METADATA,
        pinned_model=chutes_e2ee.PINNED_MODEL,
    )
    fake = FakeSDKClient()
    adapter._client = fake
    await adapter.chat_completion(
        [{"role": "user", "content": "hi"}], model=chutes_e2ee.PINNED_MODEL
    )
    body = fake.calls[0].get("extra_body") or {}
    assert body["chat_template_kwargs"] == {
        "enable_thinking": False,
        "thinking": False,
    }


@pytest.mark.asyncio
async def test_e2ee_ping_goes_through_the_sdk_not_plaintext_http() -> None:
    adapter = ChutesE2EEAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key=FAKE_KEY,
        models_metadata=TEE_METADATA,
        pinned_model=chutes_e2ee.PINNED_MODEL,
    )
    adapter._client = FakeSDKClient()
    ok, reply = await adapter.ping_test(model=chutes_e2ee.PINNED_MODEL)
    assert ok is True and reply == "hello"
    assert adapter._client.calls[0]["model"] == chutes_e2ee.PINNED_MODEL


# ---------------------------------------------------------------------------
# Guardrails
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("alias", ["default", "default:latency", "model-a,model-b", "", None])
def test_failover_aliases_are_rejected_under_e2e(alias) -> None:
    with pytest.raises(ValueError):
        chutes_e2ee.validate_e2ee_model(alias, TEE_METADATA)
    assert chutes_e2ee.is_failover_alias(alias) is True


def test_non_tee_model_is_rejected_under_e2e() -> None:
    with pytest.raises(ValueError, match="confidential_compute"):
        chutes_e2ee.validate_e2ee_model("some-org/Standard-Model", TEE_METADATA)
    # A -TEE suffix is NOT evidence of confidential compute.
    with pytest.raises(ValueError, match="confidential_compute"):
        chutes_e2ee.validate_e2ee_model("some-org/Fake-TEE", TEE_METADATA)
    assert chutes_e2ee.validate_e2ee_model(chutes_e2ee.PINNED_MODEL, TEE_METADATA) == (
        chutes_e2ee.PINNED_MODEL
    )


def test_tee_listing_filters_on_the_boolean_not_the_name() -> None:
    assert chutes_e2ee.tee_model_ids(TEE_METADATA) == [chutes_e2ee.PINNED_MODEL]
    raw = [
        {"id": "org/Model-TEE"},  # suffix only
        {"id": "org/Real-TEE", "confidential_compute": True},  # declared boolean
    ]
    assert chutes_e2ee.tee_model_ids(raw) == ["org/Real-TEE"]
    with pytest.raises(ValueError, match="startup check"):
        chutes_e2ee.validate_e2ee_model(chutes_e2ee.PINNED_MODEL, [])


def test_model_entry_keeps_the_declared_confidential_compute_boolean() -> None:
    adapter = OpenAICompatAdapter(base_url=chutes_e2ee.DEFAULT_BASE_URL, api_key=FAKE_KEY)
    tee = adapter._parse_model_entry(
        {"id": "org/TEE", "confidential_compute": True, "capabilities": {"cortex": True}}
    )
    standard = adapter._parse_model_entry(
        {"id": "org/Standard", "confidential_compute": False}
    )
    assert tee.capabilities["confidential_compute"] is True
    assert standard.capabilities["confidential_compute"] is False
    assert chutes_e2ee.tee_model_ids([tee.to_dict(), standard.to_dict()]) == ["org/TEE"]


@pytest.mark.asyncio
async def test_e2ee_chat_refuses_alias_or_non_tee_before_any_request() -> None:
    adapter = ChutesE2EEAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL,
        api_key=FAKE_KEY,
        models_metadata=TEE_METADATA,
        pinned_model=chutes_e2ee.PINNED_MODEL,
    )
    fake = FakeSDKClient()
    adapter._client = fake
    with pytest.raises(ValueError, match="alias"):
        await adapter.chat_completion(
            [{"role": "user", "content": "hi"}], model="default"
        )
    with pytest.raises(ValueError, match="confidential_compute"):
        await adapter.chat_completion(
            [{"role": "user", "content": "hi"}], model="some-org/Standard-Model"
        )
    assert fake.calls == []


def test_pinned_model_wins_over_preferences_only_when_listed() -> None:
    models = ["other/model", chutes_e2ee.PINNED_MODEL]
    assert select_default_model(models, "*deepseek*flash*", chutes_e2ee.PINNED_MODEL) == (
        chutes_e2ee.PINNED_MODEL
    )
    assert select_default_model(["other/model"], "", chutes_e2ee.PINNED_MODEL) == (
        "other/model"
    )


def test_chutes_thinking_switch_uses_chat_template_kwargs() -> None:
    """Chutes reasoning chutes default thinking ON; SyntH's off switch must
    actually reach the gateway as vLLM-style chat_template_kwargs."""
    plain = OpenAICompatAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL, api_key=FAKE_KEY, provider_tag="chutes"
    )
    body: dict[str, Any] = {}
    assert plain._resolve_disable_thinking({}, body) is True
    assert body == {
        "chat_template_kwargs": {"enable_thinking": False, "thinking": False}
    }

    enabled_body: dict[str, Any] = {}
    assert plain._resolve_disable_thinking({"enable_thinking": True}, enabled_body) is False
    assert enabled_body == {
        "chat_template_kwargs": {"enable_thinking": True, "thinking": True}
    }

    # An explicit template value from extra_config is never overridden.
    explicit: dict[str, Any] = {"chat_template_kwargs": {"enable_thinking": True}}
    plain._resolve_disable_thinking({}, explicit)
    assert explicit["chat_template_kwargs"]["enable_thinking"] is True
    assert explicit["chat_template_kwargs"]["thinking"] is False


def test_reasoning_effort_maps_to_chutes_levels() -> None:
    """Chutes accepts low|high|max; medium maps to high, none sends no effort."""
    plain = OpenAICompatAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL, api_key=FAKE_KEY, provider_tag="chutes"
    )

    low_body: dict[str, Any] = {}
    plain._resolve_disable_thinking({"reasoning_effort": "low"}, low_body)
    assert low_body["reasoning_effort"] == "low"
    assert low_body["chat_template_kwargs"] == {
        "enable_thinking": True,
        "thinking": True,
    }

    medium_body: dict[str, Any] = {}
    plain._resolve_disable_thinking({"reasoning_effort": "medium"}, medium_body)
    assert medium_body["reasoning_effort"] == "high"

    max_body: dict[str, Any] = {}
    plain._resolve_disable_thinking({"reasoning_effort": "max"}, max_body)
    assert max_body["reasoning_effort"] == "max"

    none_body: dict[str, Any] = {}
    plain._resolve_disable_thinking({"reasoning_effort": "none"}, none_body)
    assert "reasoning_effort" not in none_body
    assert none_body["chat_template_kwargs"] == {
        "enable_thinking": False,
        "thinking": False,
    }


def test_reasoning_effort_on_generic_openai_endpoints() -> None:
    generic = OpenAICompatAdapter(base_url="http://127.0.0.1:8081/v1", api_key=FAKE_KEY)
    body: dict[str, Any] = {}
    generic._resolve_disable_thinking({"reasoning_effort": "none"}, body)
    assert body == {"reasoning_effort": "none"}
    high: dict[str, Any] = {}
    generic._resolve_disable_thinking({"reasoning_effort": "max"}, high)
    assert high == {"reasoning_effort": "high"}


@pytest.mark.asyncio
async def test_reasoning_effort_rejection_retries_once_without_it() -> None:
    adapter = OpenAICompatAdapter(
        base_url=chutes_e2ee.DEFAULT_BASE_URL, api_key=FAKE_KEY, provider_tag="chutes"
    )

    class EffortRejected(BadRequest):
        def __init__(self) -> None:
            Exception.__init__(
                self, "Error code: 400 - Bad Request (unsupported reasoning_effort)"
            )
            self.status_code = 400

    fake = FakeSDKClient(errors=[EffortRejected()])
    adapter._client = fake
    response = await adapter.chat_completion(
        [{"role": "user", "content": "hi"}],
        model=chutes_e2ee.PINNED_MODEL,
        reasoning_effort="max",
    )
    assert response.content == "hello"
    assert fake.calls[0]["extra_body"]["reasoning_effort"] == "max"
    assert "reasoning_effort" not in fake.calls[1]["extra_body"]


def test_toggle_accepts_boolean_and_string_values() -> None:
    assert chutes_e2ee.e2ee_enabled({"chutes_e2ee": True}) is True
    assert chutes_e2ee.e2ee_enabled({"chutes_e2ee": "true"}) is True
    assert chutes_e2ee.e2ee_enabled({"chutes_e2ee": False}) is False
    assert chutes_e2ee.e2ee_enabled({}) is False


def test_preset_json_has_no_key_and_is_valid_json() -> None:
    raw = (ROOT / "providers/chutes.json").read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data["api_key_placeholder"] and "cpk_" in data["api_key_placeholder"]
    assert data["extra_config"]["chutes_e2ee"] is False
    assert len(data["extra_fields"]) == 3
