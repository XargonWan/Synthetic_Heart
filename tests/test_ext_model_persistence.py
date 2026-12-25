"""Tests that setting a model on an external Cortex engine persists to the DB."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import cast

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.requests import Request

from core.external_endpoints.bridges.cortex_bridge import ExternalCortexEngine
from core.external_endpoints.models import EndpointProtocol, ExternalEndpoint
from core.external_endpoints.registry import ExternalEndpointRegistry
from core.prompt_request import Attachment, PromptRequest, RuntimeContext, Turn
from core.webui import SynthWebUIInterface


def _make_endpoint(
    ep_id: int = 1, default_model: str | None = None
) -> ExternalEndpoint:
    return ExternalEndpoint(
        id=ep_id,
        name="my_ep",
        display_label="My EP",
        protocol=EndpointProtocol.OPENAI,
        base_url="http://localhost:11435",
        api_key_enc=None,
        enabled=True,
        capabilities={},
        subsystem_map={"cortex": True},
        available_models=["model-a", "model-b"],
        default_model=default_model,
        probe_status="success",
        last_probe_at=None,
        extra_config={},
    )


def test_set_model_persists_to_db(monkeypatch):
    """POST /api/components/cortex/model for an external endpoint engine must call
    ExternalEndpointRegistry.set_default_model so the selection survives restart."""

    endpoint = _make_endpoint()
    adapter_mock = MagicMock()
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    # Mock the Cortex registry to return our bridge for "ext_my_ep"
    mock_registry = MagicMock()
    mock_registry.get_engine.return_value = bridge

    set_default_model_mock = AsyncMock()
    mock_ext_registry = MagicMock()
    mock_ext_registry.set_default_model = set_default_model_mock

    webui = SynthWebUIInterface(autostart=False)
    client = TestClient(webui.app)

    with (
        patch(
            "core.cortex_registry.get_cortex_registry",
            return_value=mock_registry,
        ),
        patch(
            "core.external_endpoints.registry.get_external_endpoint_registry",
            return_value=mock_ext_registry,
        ),
    ):
        resp = client.post(
            "/api/components/cortex/model",
            json={"engine": "my_ep", "model": "model-b"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["model"] == "model-b"

    # The DB persist must have been called exactly once with the right args
    set_default_model_mock.assert_awaited_once_with(1, "model-b")


def test_generate_response_retries_on_connection_error(monkeypatch):
    """ExternalCortexEngine.generate_response should retry connection failures."""

    endpoint = _make_endpoint()
    endpoint.extra_config = {"retry_attempts": 2, "retry_backoff": 0.0}
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(
        side_effect=[ConnectionError("Connection error"), MagicMock(content="retry-ok")]
    )
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    with patch(
        "core.external_endpoints.bridges.cortex_bridge.asyncio.sleep", return_value=None
    ):
        result = asyncio.run(
            bridge.generate_response([{"role": "user", "content": "hi"}])
        )

    assert result == "retry-ok"
    assert adapter_mock.chat_completion.call_count == 2


def test_generate_response_retries_on_unavailable_api_error(monkeypatch):
    """ExternalCortexEngine.generate_response should retry transient provider overloads."""

    endpoint = _make_endpoint()
    endpoint.extra_config = {"retry_attempts": 2, "retry_backoff": 0.0}
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(
        side_effect=[
            Exception(
                "503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.', 'status': 'UNAVAILABLE'}}"
            ),
            MagicMock(content="retry-ok"),
        ]
    )
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    with patch(
        "core.external_endpoints.bridges.cortex_bridge.asyncio.sleep", return_value=None
    ):
        result = asyncio.run(
            bridge.generate_response([{"role": "user", "content": "hi"}])
        )

    assert result == "retry-ok"
    assert adapter_mock.chat_completion.call_count == 2


def test_generate_response_does_not_retry_timeout_by_default(monkeypatch):
    """Timeouts should fail fast unless the endpoint explicitly opts into retrying them."""

    endpoint = _make_endpoint()
    endpoint.extra_config = {"retry_attempts": 3, "retry_backoff": 0.0}
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(side_effect=asyncio.TimeoutError())
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    with patch(
        "core.external_endpoints.bridges.cortex_bridge.asyncio.sleep", return_value=None
    ) as sleep_mock:
        with pytest.raises(TimeoutError):
            asyncio.run(bridge.generate_response([{"role": "user", "content": "hi"}]))

    assert adapter_mock.chat_completion.call_count == 1
    sleep_mock.assert_not_called()


def test_generate_response_passes_bridge_timeout_to_adapter(monkeypatch):
    """The bridge timeout and adapter timeout should stay aligned."""

    endpoint = _make_endpoint()
    endpoint.extra_config = {"timeout": 42.0}
    captured: dict[str, object] = {}

    async def _chat_completion(*_args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return MagicMock(content="ok")

    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(side_effect=_chat_completion)
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    result = asyncio.run(bridge.generate_response([{"role": "user", "content": "hi"}]))

    assert result == "ok"
    assert captured["timeout"] == 42.0


def test_generate_response_tracks_empty_response_metadata() -> None:
    endpoint = _make_endpoint(default_model="model-a")
    adapter_mock = MagicMock()
    adapter_mock._last_completion_metadata = {
        "block_reason": "PROHIBITED_CONTENT",
        "prompt_blocked": True,
    }
    adapter_mock.chat_completion = AsyncMock(
        return_value=MagicMock(
            content="",
            model="model-a",
            finish_reason="safety",
        )
    )
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    result = asyncio.run(bridge.generate_response([{"role": "user", "content": "hi"}]))

    assert result == ""
    assert bridge._last_response_metadata == {
        "model": "model-a",
        "finish_reason": "safety",
        "empty_response": True,
        "block_reason": "PROHIBITED_CONTENT",
        "prompt_blocked": True,
    }


def test_handle_incoming_message_propagates_after_retry_exhaustion(monkeypatch):
    """If retries are exhausted, ExternalCortexEngine.handle_incoming_message should raise."""

    endpoint = _make_endpoint()
    endpoint.extra_config = {"retry_attempts": 2, "retry_backoff": 0.0}
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(
        side_effect=ConnectionError("Connection error")
    )
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    with patch(
        "core.external_endpoints.bridges.cortex_bridge.asyncio.sleep", return_value=None
    ):
        with pytest.raises(ConnectionError, match="Connection error"):
            asyncio.run(bridge.handle_incoming_message(None, None, {"foo": "bar"}))


def test_set_model_persist_failure_does_not_break_response(monkeypatch):
    """If the DB persist throws, the endpoint must still return HTTP 200."""

    endpoint = _make_endpoint()
    adapter_mock = MagicMock()
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    mock_registry = MagicMock()
    mock_registry.get_engine.return_value = bridge

    mock_ext_registry = MagicMock()
    mock_ext_registry.set_default_model = AsyncMock(side_effect=RuntimeError("db down"))

    webui = SynthWebUIInterface(autostart=False)
    client = TestClient(webui.app)

    with (
        patch(
            "core.cortex_registry.get_cortex_registry",
            return_value=mock_registry,
        ),
        patch(
            "core.external_endpoints.registry.get_external_endpoint_registry",
            return_value=mock_ext_registry,
        ),
    ):
        resp = client.post(
            "/api/components/cortex/model",
            json={"engine": "my_ep", "model": "model-a"},
        )

    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_handle_incoming_message_prefers_prompt_request_rendering(monkeypatch):
    """PromptRequest should be rendered as messages instead of flattened legacy JSON."""

    endpoint = _make_endpoint()
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(return_value=MagicMock(content="ok"))
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    req = PromptRequest(
        system_instruction="SYSTEM RULES",
        context_summary="CONTEXT BLOCK",
        conversation_history=[
            Turn(role="user", content="old-user"),
            Turn(role="assistant", content="old-assistant"),
        ],
        current_text="latest turn",
        runtime_ctx=RuntimeContext(username="alice"),
        mode="chat",
    )

    legacy_prompt = {
        "instructions": "legacy-instructions",
        "input": {"text": "legacy-input"},
        "__prompt_request": req,
    }

    result = asyncio.run(bridge.handle_incoming_message(None, None, legacy_prompt))
    assert result == "ok"

    await_args = adapter_mock.chat_completion.await_args
    assert await_args is not None
    sent_messages = await_args.args[0]
    assert sent_messages[0]["role"] == "system"
    assert "SYSTEM RULES" in sent_messages[0]["content"]
    assert "CONTEXT BLOCK" in sent_messages[0]["content"]

    assert sent_messages[-1]["role"] == "user"
    assert "latest turn" in sent_messages[-1]["content"]
    # If legacy flattening was used, this would include serialized keys like "input".
    assert "legacy-input" not in str(sent_messages[-1]["content"])


def test_handle_incoming_message_forwards_image_parts_with_selected_model() -> None:
    endpoint = _make_endpoint(default_model="x-ai/grok-4.1-fast")
    endpoint.capabilities = {"vision": False}
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(return_value=MagicMock(content="ok"))
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    req = PromptRequest(
        system_instruction="SYSTEM RULES",
        current_text="",
        runtime_ctx=RuntimeContext(username="alice"),
        attachments=[Attachment(mime_type="image/png", data="AAAA")],
        mode="chat",
    )

    result = asyncio.run(bridge.handle_incoming_message(None, None, req))

    assert result == "ok"
    await_args = adapter_mock.chat_completion.await_args
    assert await_args is not None
    sent_messages = await_args.args[0]
    last_content = sent_messages[-1]["content"]
    assert isinstance(last_content, list)
    assert any(part.get("type") == "image_url" for part in last_content)


def test_handle_incoming_message_downgrades_pdf_to_document_note() -> None:
    endpoint = _make_endpoint(default_model="x-ai/grok-4.1-fast")
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(return_value=MagicMock(content="ok"))
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    req = PromptRequest(
        system_instruction="SYSTEM RULES",
        current_text="Can you read this manual?",
        runtime_ctx=RuntimeContext(username="alice"),
        attachments=[
            Attachment(
                mime_type="application/pdf",
                data="AAAA",
                filename="manual.pdf",
                media_metadata={"extracted_text": "[Page 1]\nMotor spec page"},
            )
        ],
        mode="chat",
    )

    result = asyncio.run(bridge.handle_incoming_message(None, None, req))

    assert result == "ok"
    await_args = adapter_mock.chat_completion.await_args
    assert await_args is not None
    sent_messages = await_args.args[0]
    last_content = sent_messages[-1]["content"]
    assert isinstance(last_content, list)
    assert not any(part.get("type") == "image_url" for part in last_content)
    text_part = next(part for part in last_content if part.get("type") == "text")
    assert "manual.pdf" in text_part["text"]
    assert "extracted text from the attachment" in text_part["text"]
    assert "Motor spec page" in text_part["text"]


def test_handle_incoming_message_forwards_scanned_pdf_page_images() -> None:
    endpoint = _make_endpoint(default_model="x-ai/grok-4.1-fast")
    adapter_mock = MagicMock()
    adapter_mock.chat_completion = AsyncMock(return_value=MagicMock(content="ok"))
    bridge = ExternalCortexEngine(endpoint, adapter_mock)

    req = PromptRequest(
        system_instruction="SYSTEM RULES",
        current_text="Can you read this scanned manual?",
        runtime_ctx=RuntimeContext(username="alice"),
        attachments=[
            Attachment(
                mime_type="application/pdf",
                data="AAAA",
                filename="manual.pdf",
                media_metadata={
                    "page_images": [
                        {
                            "mime_type": "image/png",
                            "data": "BBBB",
                            "filename": "manual_page_1.png",
                        }
                    ]
                },
            )
        ],
        mode="chat",
    )

    result = asyncio.run(bridge.handle_incoming_message(None, None, req))

    assert result == "ok"
    await_args = adapter_mock.chat_completion.await_args
    assert await_args is not None
    sent_messages = await_args.args[0]
    last_content = sent_messages[-1]["content"]
    assert isinstance(last_content, list)
    assert any(part.get("type") == "image_url" for part in last_content)
    text_part = next(part for part in last_content if part.get("type") == "text")
    assert "manual.pdf" in text_part["text"]
    assert "page images extracted from the document" in text_part["text"]


@pytest.mark.asyncio
async def test_run_auto_probe_uses_300_second_default(monkeypatch):
    webui = SynthWebUIInterface(autostart=False)
    endpoint = _make_endpoint()
    registry = SimpleNamespace(
        get_endpoint=AsyncMock(return_value=endpoint),
        set_probe_result=AsyncMock(),
    )
    probe_result = SimpleNamespace(
        status="success",
        capabilities={"cortex": True},
        models=["gemini-3-flash-preview"],
        models_metadata=[],
        ping_echo="pong",
        error_message="",
        ping_inconclusive=False,
    )
    captured: dict[str, object] = {}

    async def fake_wait_for(awaitable, timeout):
        captured["timeout"] = timeout
        return await awaitable

    monkeypatch.delenv("EXTERNAL_ENDPOINT_PROBE_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr("asyncio.wait_for", fake_wait_for)

    with patch(
        "core.external_endpoints.probe.probe_endpoint",
        AsyncMock(return_value=probe_result),
    ):
        result = await webui._run_auto_probe(1, "secret", registry)

    assert captured["timeout"] == 300.0
    assert result["models"] == ["gemini-3-flash-preview"]
    registry.set_probe_result.assert_awaited_once_with(
        1,
        status="success",
        capabilities={"cortex": True},
        models=["gemini-3-flash-preview"],
        models_metadata=[],
        ping_inconclusive=False,
    )


@pytest.mark.asyncio
async def test_ping_external_endpoint_uses_300_second_timeout(monkeypatch):
    webui = SynthWebUIInterface(autostart=False)
    endpoint = _make_endpoint()
    ping_test = AsyncMock(return_value=(True, "pong"))
    adapter = SimpleNamespace(ping_test=ping_test)
    registry = SimpleNamespace(get_endpoint=AsyncMock(return_value=endpoint))

    class DummyRequest:
        async def json(self):
            return {"model": "gemini-3-flash-preview"}

    with (
        patch(
            "core.external_endpoints.registry.get_external_endpoint_registry",
            return_value=registry,
        ),
        patch(
            "core.external_endpoints.crypto.decrypt_api_key",
            return_value="secret",
        ),
        patch(
            "core.external_endpoints.probe.get_adapter_for_endpoint",
            return_value=adapter,
        ),
    ):
        response = await webui.ping_external_endpoint(1, cast(Request, DummyRequest()))

    assert response.status_code == 200
    ping_test.assert_awaited_once_with(
        model="gemini-3-flash-preview",
        timeout=300.0,
    )


class _DummyJsonRequest:
    def __init__(self, payload: dict | None = None) -> None:
        self._payload = payload or {}

    async def json(self):
        return self._payload


async def _vision_test_ok(
    endpoint: ExternalEndpoint,
) -> tuple[SynthWebUIInterface, JSONResponse, AsyncMock]:
    """Common mocks: registry returning *endpoint*, adapter with describe_image."""
    from core.webui import SynthWebUIInterface

    webui = SynthWebUIInterface(autostart=False)
    describe_image = AsyncMock(return_value="a blue and red gradient")
    adapter = SimpleNamespace(describe_image=describe_image)
    registry = SimpleNamespace(get_endpoint=AsyncMock(return_value=endpoint))

    with (
        patch(
            "core.external_endpoints.registry.get_external_endpoint_registry",
            return_value=registry,
        ),
        patch(
            "core.external_endpoints.crypto.decrypt_api_key",
            return_value="secret",
        ),
        patch(
            "core.external_endpoints.probe.get_adapter_for_endpoint",
            return_value=adapter,
        ),
    ):
        response: JSONResponse = await webui.test_external_endpoint_vision(
            endpoint.id, cast(Request, _DummyJsonRequest({}))
        )

    return webui, response, describe_image


@pytest.mark.asyncio
async def test_vision_test_uses_endpoint_default_model() -> None:
    endpoint = _make_endpoint(default_model="model-a")
    webui, response, describe_image = await _vision_test_ok(endpoint)

    assert response.status_code == 200
    data = json.loads(bytes(response.body))
    assert data["ok"] is True
    assert data["model"] == "model-a"
    assert data["description"] == "a blue and red gradient"
    describe_image.assert_awaited_once()
    call_args = describe_image.await_args
    assert call_args is not None
    assert call_args.kwargs.get("model") == "model-a"


@pytest.mark.asyncio
async def test_vision_test_falls_back_to_vision_capable_model() -> None:
    from core.webui import SynthWebUIInterface

    endpoint = ExternalEndpoint(
        id=2,
        name="ep2",
        display_label="EP 2",
        protocol=EndpointProtocol.OPENAI,
        base_url="http://localhost:11435",
        api_key_enc=None,
        enabled=True,
        capabilities={},
        subsystem_map={"cortex": True},
        available_models=["model-a", "model-b"],
        default_model=None,
        probe_status="success",
        last_probe_at=None,
        extra_config={},
        models_metadata=[
            {"id": "model-a", "capabilities": {"cortex": True}},
            {"id": "model-b", "capabilities": {"vision": True}},
        ],
    )

    webui = SynthWebUIInterface(autostart=False)
    describe_image = AsyncMock(return_value="a blue and red gradient")
    adapter = SimpleNamespace(describe_image=describe_image)
    registry = SimpleNamespace(get_endpoint=AsyncMock(return_value=endpoint))

    with (
        patch(
            "core.external_endpoints.registry.get_external_endpoint_registry",
            return_value=registry,
        ),
        patch(
            "core.external_endpoints.crypto.decrypt_api_key",
            return_value="secret",
        ),
        patch(
            "core.external_endpoints.probe.get_adapter_for_endpoint",
            return_value=adapter,
        ),
    ):
        response: JSONResponse = await webui.test_external_endpoint_vision(
            endpoint.id, cast(Request, _DummyJsonRequest({}))
        )

    assert response.status_code == 200
    data = json.loads(bytes(response.body))
    assert data["ok"] is True
    assert data["model"] == "model-b"


@pytest.mark.asyncio
async def test_vision_test_empty_description_reports_failure() -> None:
    endpoint = _make_endpoint(default_model="model-a")
    webui = SynthWebUIInterface(autostart=False)
    describe_image = AsyncMock(return_value=None)
    adapter = SimpleNamespace(describe_image=describe_image)
    registry = SimpleNamespace(get_endpoint=AsyncMock(return_value=endpoint))

    with (
        patch(
            "core.external_endpoints.registry.get_external_endpoint_registry",
            return_value=registry,
        ),
        patch(
            "core.external_endpoints.crypto.decrypt_api_key",
            return_value="secret",
        ),
        patch(
            "core.external_endpoints.probe.get_adapter_for_endpoint",
            return_value=adapter,
        ),
    ):
        response: JSONResponse = await webui.test_external_endpoint_vision(
            endpoint.id, cast(Request, _DummyJsonRequest({}))
        )

    assert response.status_code == 200
    data = json.loads(bytes(response.body))
    assert data["ok"] is False
    assert "no description" in data["error"].lower()
    assert data["elapsed_ms"] >= 0


# ---------------------------------------------------------------------------
# Probe persistence must not erase usable state
# ---------------------------------------------------------------------------


class _CapturingCursor:
    def __init__(self, captured: dict) -> None:
        self._captured = captured

    async def execute(self, query, params=None):
        # Every statement is kept: the registry may run follow-up queries
        # (auto-select of a default model, cortex auto-activation), so an
        # assertion on "the last statement" is not stable.
        self._captured.setdefault("statements", []).append((query, params))

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


def _statement_matching(captured: dict, needle: str) -> tuple[str, tuple]:
    """Return the first captured (query, params) whose SQL contains *needle*."""
    for query, params in captured.get("statements", []):
        if needle in query:
            return query, params
    raise AssertionError(
        f"no captured statement contains {needle!r}; got "
        f"{[q for q, _ in captured.get('statements', [])]}"
    )


class _CapturingConn:
    def __init__(self, captured: dict) -> None:
        self._captured = captured

    def cursor(self, *args, **kwargs):
        return _CapturingCursor(self._captured)

    async def commit(self):
        self._captured["committed"] = True


class _CapturingConnCtx:
    def __init__(self, captured: dict) -> None:
        self._captured = captured

    async def __aenter__(self):
        return _CapturingConn(self._captured)

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_set_probe_result_keeps_stored_models_when_probe_reports_none(
    monkeypatch,
) -> None:
    """A probe that returned no models must not blank the stored catalogue.

    The bounded probe steps return partial results, so an empty listing (a
    provider that timed out) would otherwise overwrite a perfectly good model
    list with ``[]`` and empty the WebUI's model selector.
    """
    captured: dict = {}
    registry = ExternalEndpointRegistry()
    stored = _make_endpoint()
    stored.capabilities = {"cortex": True}
    stored.available_models = ["model-a", "model-b"]

    monkeypatch.setattr(
        "core.external_endpoints.registry._ensure_table", AsyncMock(return_value=None)
    )
    monkeypatch.setattr("core.db.get_conn_ctx", lambda: _CapturingConnCtx(captured))
    monkeypatch.setattr(registry, "get_endpoint", AsyncMock(return_value=stored))
    monkeypatch.setattr(registry, "_sync_registries", AsyncMock(return_value=None))

    await registry.set_probe_result(
        endpoint_id=7,
        status="failed",
        capabilities={},
        models=[],
    )

    query, params = _statement_matching(captured, "UPDATE external_endpoints")
    assert "available_models" not in query
    assert "models_metadata" not in query
    assert params[0] == "failed"
    # Stored capabilities survive an empty probe result.
    assert params[1] == '{"cortex": true}'
    assert isinstance(params[2], datetime)
    assert params[2].tzinfo == timezone.utc
    assert params[4] == 7
    assert captured["committed"] is True


@pytest.mark.asyncio
async def test_inconclusive_ping_keeps_stored_cortex_capability(monkeypatch) -> None:
    """A connection-error ping must not deregister a working cortex engine."""
    captured: dict = {}
    registry = ExternalEndpointRegistry()
    stored = _make_endpoint()
    stored.capabilities = {"cortex": True, "confidential_compute": True}

    monkeypatch.setattr(
        "core.external_endpoints.registry._ensure_table", AsyncMock(return_value=None)
    )
    monkeypatch.setattr("core.db.get_conn_ctx", lambda: _CapturingConnCtx(captured))
    monkeypatch.setattr(registry, "get_endpoint", AsyncMock(return_value=stored))
    monkeypatch.setattr(registry, "_sync_registries", AsyncMock(return_value=None))

    await registry.set_probe_result(
        endpoint_id=7,
        status="success",
        capabilities={
            "confidential_compute": True,
            "cortex": False,
            "vox": False,
            "auris": False,
            "live": False,
            "vision": False,
        },
        models=["model-a"],
        ping_inconclusive=True,
    )

    query, params = _statement_matching(captured, "UPDATE external_endpoints")
    assert "available_models" in query
    written = json.loads(params[1])
    assert written["cortex"] is True
    assert written["confidential_compute"] is True


@pytest.mark.asyncio
async def test_set_probe_result_writes_models_when_probe_reports_them(
    monkeypatch,
) -> None:
    captured: dict = {}
    registry = ExternalEndpointRegistry()

    monkeypatch.setattr(
        "core.external_endpoints.registry._ensure_table", AsyncMock(return_value=None)
    )
    monkeypatch.setattr("core.db.get_conn_ctx", lambda: _CapturingConnCtx(captured))
    # A default model is already set, so the post-probe auto-select UPDATE does
    # not run and the captured statement stays the probe-result write.
    monkeypatch.setattr(
        registry,
        "get_endpoint",
        AsyncMock(return_value=_make_endpoint(default_model="model-a")),
    )
    monkeypatch.setattr(registry, "_sync_registries", AsyncMock(return_value=None))

    await registry.set_probe_result(
        endpoint_id=7,
        status="success",
        capabilities={"cortex": True},
        models=["model-a"],
    )

    query, params = _statement_matching(captured, "UPDATE external_endpoints")
    assert "available_models" in query
    assert params[1] == '{"cortex": true}'
    assert params[2] == '["model-a"]'


@pytest.mark.asyncio
async def test_vision_test_sends_a_photo_sized_jpeg_and_reports_timing() -> None:
    """The probe must stress what a chat photo stresses, and say how long it took."""
    endpoint = _make_endpoint(default_model="model-a")
    _webui, response, describe_image = await _vision_test_ok(endpoint)

    data = json.loads(bytes(response.body))
    assert data["ok"] is True
    assert isinstance(data["elapsed_ms"], int)
    assert data["slow"] is False
    assert 80 * 1024 < data["image_bytes"] < 400 * 1024
    call_args = describe_image.await_args
    assert call_args is not None
    sent = call_args.args[0]
    assert sent[:2] == b"\xff\xd8", "the probe image is a JPEG"
    assert len(sent) == data["image_bytes"]


@pytest.mark.asyncio
async def test_vision_test_picked_model_beats_the_endpoints_iris_model() -> None:
    """Probing a model the person chose must not silently test ``iris_model``."""
    from core.webui import SynthWebUIInterface

    endpoint = _make_endpoint(default_model="model-a")
    endpoint.extra_config = {"iris_model": "iris-m"}
    webui = SynthWebUIInterface(autostart=False)
    describe_image = AsyncMock(return_value="a clown")
    adapter = SimpleNamespace(describe_image=describe_image)
    registry = SimpleNamespace(get_endpoint=AsyncMock(return_value=endpoint))
    with (
        patch(
            "core.external_endpoints.registry.get_external_endpoint_registry",
            return_value=registry,
        ),
        patch("core.external_endpoints.crypto.decrypt_api_key", return_value="k"),
        patch(
            "core.external_endpoints.probe.get_adapter_for_endpoint",
            return_value=adapter,
        ),
    ):
        await webui.test_external_endpoint_vision(
            endpoint.id, cast(Request, _DummyJsonRequest({"model": "picked"}))
        )
        await webui.test_external_endpoint_vision(
            endpoint.id, cast(Request, _DummyJsonRequest({}))
        )

    first, second = describe_image.await_args_list
    assert first.kwargs["model"] == "picked"
    assert second.kwargs["model"] == "iris-m"


@pytest.mark.asyncio
async def test_set_probe_result_keeps_the_stored_image_probes(monkeypatch) -> None:
    """Re-listing an endpoint's models must not erase which models passed the image probe."""
    captured: dict = {}
    registry = ExternalEndpointRegistry()
    stored = _make_endpoint(default_model="model-a")
    stored.models_metadata = [
        {"id": "model-a", "capabilities": {}, "vision_probe": {"ok": True}}
    ]

    monkeypatch.setattr(
        "core.external_endpoints.registry._ensure_table", AsyncMock(return_value=None)
    )
    monkeypatch.setattr("core.db.get_conn_ctx", lambda: _CapturingConnCtx(captured))
    monkeypatch.setattr(registry, "get_endpoint", AsyncMock(return_value=stored))
    monkeypatch.setattr(registry, "_sync_registries", AsyncMock(return_value=None))

    await registry.set_probe_result(
        endpoint_id=7,
        status="success",
        capabilities={"cortex": True},
        models=["model-a", "model-b"],
        models_metadata=[
            {"id": "model-a", "capabilities": {}},
            {"id": "model-b", "capabilities": {}},
        ],
    )

    _query, params = _statement_matching(captured, "models_metadata = %s")
    written = json.loads(params[3])
    assert written[0]["vision_probe"] == {"ok": True}
    assert "vision_probe" not in written[1]
