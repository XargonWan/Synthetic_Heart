"""Protocol-extension TTS calls keep their cortex API / Langfuse trace."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from core.extensions.manifest import ProtocolProvision
from core.extensions import protocols


class _Session:
    extension_id = "official/protocol_fish"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], float | None]] = []

    async def call(
        self, method: str, params: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        self.calls.append((method, params, timeout))
        return {"path": "speech.wav"}


class _Media:
    def __init__(self, audio: bytes | None) -> None:
        self.audio = audio
        self.taken: list[tuple[str, str]] = []

    async def take_inbound(self, extension_id: str, path: str) -> bytes | None:
        self.taken.append((extension_id, path))
        return self.audio


def _endpoint() -> Any:
    return SimpleNamespace(
        name="fish-audio",
        base_url="https://api.fish.audio/v1/tts",
        default_model=None,
        extra_config={
            "provider_id": "fish_audio",
            "tts_model": "s3-pro-free",
            "tts_output_format": "wav",
            "tts_reference_id": "voice-123",
            "tts_extra_payload": {
                "prosody": {"speed": 1.1},
                "temperature": 0.6,
                "top_p": 0.8,
            },
        },
    )


def _adapter(media: _Media | None = None) -> tuple[Any, _Session]:
    session = _Session()
    adapter_cls = protocols.adapter_class()
    adapter = adapter_cls(
        session,
        ProtocolProvision(name="fish", ops=("tts",)),
        _endpoint(),
        "fish-key",
        media or _Media(b"RIFF-test"),
        None,
        None,
    )
    adapter._engine_label = "fish-audio"
    return adapter, session


@pytest.mark.asyncio
async def test_extension_tts_records_request_and_audio_response(monkeypatch) -> None:
    requests: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []

    def fake_request(engine: str, **kwargs: Any) -> None:
        requests.append({"engine": engine, **kwargs})

    def fake_response(engine: str, **kwargs: Any) -> None:
        responses.append({"engine": engine, **kwargs})

    monkeypatch.setattr(protocols, "log_cortex_request", fake_request)
    monkeypatch.setattr(protocols, "log_cortex_response", fake_response)

    media = _Media(b"RIFF-audio")
    adapter, session = _adapter(media)

    result = await adapter.generate_tts(
        "Hello from Fish", voice=None, model="s3-pro-free", format="wav"
    )

    assert result == b"RIFF-audio"
    assert session.calls and session.calls[0][0] == "protocol.request"
    assert requests[0]["engine"] == "fish_audio:fish-audio"
    assert requests[0]["model"] == "s3-pro-free"
    assert requests[0]["payload"] == {
        "task": "generate_tts",
        "text_length": len("Hello from Fish"),
        "reference_id": "voice-123",
        "format": "wav",
        "extra_payload": {
            "prosody": {"speed": 1.1},
            "temperature": 0.6,
            "top_p": 0.8,
        },
    }
    assert responses[0]["engine"] == "fish_audio:fish-audio"
    assert responses[0]["model"] == "s3-pro-free"
    assert responses[0]["status"] == 200
    assert responses[0]["body"] == "<audio: 10 bytes>"
    assert isinstance(responses[0]["elapsed_ms"], float)
    assert media.taken == [("official/protocol_fish", "speech.wav")]


@pytest.mark.asyncio
async def test_extension_tts_records_empty_audio_as_error(monkeypatch) -> None:
    requests: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []
    monkeypatch.setattr(
        protocols,
        "log_cortex_request",
        lambda engine, **kwargs: requests.append({"engine": engine, **kwargs}),
    )
    monkeypatch.setattr(
        protocols,
        "log_cortex_response",
        lambda engine, **kwargs: responses.append({"engine": engine, **kwargs}),
    )

    adapter, _ = _adapter(_Media(None))
    result = await adapter.generate_tts("Hello")

    assert result is None
    assert len(requests) == 1
    assert responses[0]["error"] == "extension returned no audio"
    assert "status" not in responses[0]


@pytest.mark.asyncio
async def test_extension_tts_records_extension_failure_and_reraises(
    monkeypatch,
) -> None:
    requests: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []
    monkeypatch.setattr(
        protocols,
        "log_cortex_request",
        lambda engine, **kwargs: requests.append({"engine": engine, **kwargs}),
    )
    monkeypatch.setattr(
        protocols,
        "log_cortex_response",
        lambda engine, **kwargs: responses.append({"engine": engine, **kwargs}),
    )

    class _FailingSession(_Session):
        async def call(
            self, method: str, params: dict[str, Any], *, timeout: float | None = None
        ) -> dict[str, Any]:
            raise RuntimeError("extension timed out")

    session = _FailingSession()
    adapter_cls = protocols.adapter_class()
    adapter = adapter_cls(
        session,
        ProtocolProvision(name="fish", ops=("tts",)),
        _endpoint(),
        "fish-key",
        _Media(b"RIFF-test"),
        None,
        None,
    )
    adapter._engine_label = "fish-audio"

    with pytest.raises(RuntimeError, match="extension timed out"):
        await adapter.generate_tts("Hello")

    assert len(requests) == 1
    assert responses[0]["error"] == "RuntimeError: extension timed out"
    assert isinstance(responses[0]["elapsed_ms"], float)
