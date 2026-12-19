"""A vision call that fails says why in the log (it used to fail silently for Anthropic)."""

from __future__ import annotations

from typing import Any

import pytest

from core.external_endpoints.adapters import anthropic_adapter
from core.external_endpoints.adapters.anthropic_adapter import AnthropicAdapter
from core.external_endpoints.bridges import iris_bridge
from core.external_endpoints.models import EndpointProtocol, ExternalEndpoint


class _Resp:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = body

    async def __aenter__(self) -> "_Resp":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def json(self, **_: Any) -> Any:
        return self._body


class _Session:
    def __init__(self, resp: _Resp | Exception) -> None:
        self._resp = resp

    async def __aenter__(self) -> "_Session":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def post(self, *_: Any, **__: Any) -> _Resp:
        if isinstance(self._resp, Exception):
            raise self._resp
        return self._resp


def _patch_session(monkeypatch: pytest.MonkeyPatch, resp: _Resp | Exception) -> None:
    monkeypatch.setattr(
        anthropic_adapter.aiohttp, "ClientSession", lambda *a, **k: _Session(resp)
    )


def _adapter() -> AnthropicAdapter:
    adapter = AnthropicAdapter("k", "https://proxy.example")
    adapter._engine_label = "logfare-claude"
    return adapter


@pytest.mark.asyncio
async def test_anthropic_vision_http_error_is_logged_with_status_and_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(anthropic_adapter, "log_warning", seen.append)
    _patch_session(
        monkeypatch,
        _Resp(400, {"error": {"message": "unknown model: gemma4-meromero"}}),
    )
    out = await _adapter().describe_image(
        b"\xff\xd8\xff", "image/jpeg", model="gemma4-meromero"
    )
    assert out is None
    assert len(seen) == 1
    assert "logfare-claude" in seen[0]
    assert "HTTP 400" in seen[0]
    assert "unknown model: gemma4-meromero" in seen[0]
    assert "model=gemma4-meromero" in seen[0]


@pytest.mark.asyncio
async def test_anthropic_vision_exception_is_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(anthropic_adapter, "log_warning", seen.append)
    _patch_session(monkeypatch, RuntimeError("connection reset"))
    assert await _adapter().describe_image(b"\xff\xd8\xff", "image/jpeg") is None
    assert len(seen) == 1 and "connection reset" in seen[0]


@pytest.mark.asyncio
async def test_iris_bridge_warns_when_an_adapter_gives_no_description(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    class _Empty:
        async def describe_image(self, *_: Any, **__: Any) -> str | None:
            return None

    endpoint = ExternalEndpoint(
        id=1,
        name="logfare-claude",
        display_label="Logfare Claude",
        protocol=EndpointProtocol.ANTHROPIC,
        base_url="https://proxy.example",
        api_key_enc=None,
        enabled=True,
        capabilities={"vision": True},
        subsystem_map={},
        available_models=[],
        default_model="gemma-4-31b-it",
        probe_status="success",
        last_probe_at=None,
        extra_config={},
    )
    seen: list[str] = []
    monkeypatch.setattr(iris_bridge, "log_warning", seen.append)
    image = tmp_path / "x.jpg"
    image.write_bytes(b"\xff\xd8\xff")
    engine = iris_bridge.ExternalIrisEngine(endpoint, _Empty())  # type: ignore[arg-type]
    assert await engine.describe_image(str(image), "image/jpeg") is None
    assert len(seen) == 1
    assert "logfare-claude" in seen[0] and "gemma-4-31b-it" in seen[0]
