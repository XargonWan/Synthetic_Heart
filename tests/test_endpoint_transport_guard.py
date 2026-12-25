"""Removing an extension must never downgrade its transport to plaintext."""

from typing import Any
from types import SimpleNamespace

import pytest

from core.external_endpoints.models import EndpointProtocol
from core.external_endpoints.probe import get_adapter_for_endpoint
from core.external_endpoints.adapters.openai_compat import OpenAICompatAdapter


@pytest.mark.parametrize("protocol", [EndpointProtocol.OPENAI, EndpointProtocol.CUSTOM])
@pytest.mark.parametrize("value", [True, "true", "ON", 1])
def test_plain_adapter_refuses_encrypted_transport(
    protocol: EndpointProtocol, value: Any
) -> None:
    endpoint: Any = SimpleNamespace(
        protocol=protocol,
        name="example",
        base_url="https://example.invalid/v1",
        extra_config={"example_e2ee": value},
        models_metadata=[],
    )
    with pytest.raises(ValueError, match="encrypted transport"):
        get_adapter_for_endpoint(endpoint)


def test_unavailable_extension_protocol_does_not_fall_back() -> None:
    endpoint: Any = SimpleNamespace(protocol=EndpointProtocol("unavailable_example"))
    with pytest.raises(ValueError, match="Unsupported protocol"):
        get_adapter_for_endpoint(endpoint)


def test_reasoning_effort_on_generic_openai_endpoints() -> None:
    generic = OpenAICompatAdapter(base_url="http://127.0.0.1:8081/v1", api_key="")
    body: dict[str, Any] = {}
    generic._resolve_disable_thinking({"reasoning_effort": "none"}, body)
    assert body == {"reasoning_effort": "none"}
    high: dict[str, Any] = {}
    generic._resolve_disable_thinking({"reasoning_effort": "max"}, high)
    assert high == {"reasoning_effort": "high"}
