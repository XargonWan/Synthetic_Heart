import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from core.extensions import protocols
from core.extensions.manifest import ProtocolProvision
from core.cortex_api_logger import _normalize_langfuse_usage


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [None, 0, 1536, "cancel", "error"])
async def test_chat_usage(monkeypatch, cached):
    monkeypatch.setenv("CORTEX_LANGFUSE_REDACT_PAYLOADS", "true")
    start, end = Mock(), Mock()
    monkeypatch.setattr(protocols, "log_cortex_request", start)
    monkeypatch.setattr(protocols, "log_cortex_response", end)
    adapter = protocols.adapter_class()(
        SimpleNamespace(),
        ProtocolProvision(name="chutes", ops=("chat",)),
        SimpleNamespace(name="chutes", default_model="pin"),
        "private-key",
        None,
        None,
    )
    usage = {"prompt_tokens": 2000, "completion_tokens": 20}
    if isinstance(cached, int):
        usage["cached_tokens"] = cached
    ask = AsyncMock(
        return_value={"content": "private-result", "model": "pin", "usage": usage}
    )
    monkeypatch.setattr(adapter, "_ask", ask)
    messages = [{"role": "user", "content": "private-message"}]
    if isinstance(cached, str):
        exc = asyncio.CancelledError if cached == "cancel" else RuntimeError
        ask.side_effect = exc("private-error")
        with pytest.raises(exc):
            await adapter.chat_completion(messages)
        assert end.call_args.kwargs["error"] == exc.__name__
    else:
        response = await adapter.chat_completion(messages)
        assert response.usage == usage and response.content == "private-result"
        start.assert_called_once()
        end.assert_called_once()
        _, details = _normalize_langfuse_usage(end.call_args.kwargs["usage"])
        assert details["prompt_tokens"] == 2000
        assert details.get("cache_read_input_tokens") == cached
    assert start.call_args.args == end.call_args.args == ("chutes:chutes",)
    assert "private-" not in repr((start.call_args, end.call_args))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["false", "true", "unknown"])
@pytest.mark.parametrize(
    "alias", [None, "0123456789abcdef", "raw-instance", "1234567890abcdef\n", 42]
)
async def test_chutes_trace_content(monkeypatch, mode, alias):
    from core import cortex_api_logger as cal

    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_REDACT_PAYLOADS", mode)
    client, file_log = Mock(), Mock()
    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: client)
    monkeypatch.setattr(cal, "_get_logger", lambda: file_log)
    adapter = protocols.adapter_class()(
        SimpleNamespace(),
        ProtocolProvision(name="chutes", ops=("chat",)),
        SimpleNamespace(name="chutes", default_model="pin"),
        "secret-key",
        None,
        None,
    )
    monkeypatch.setattr(
        adapter,
        "_ask",
        AsyncMock(
            return_value={
                "content": "example-answer",
                "model": "pin",
                "usage": {},
                "cache_worker": alias,
            }
        ),
    )
    await adapter.chat_completion(
        [{"role": "user", "content": "example-input", "api_key": "secret-key"}],
        headers={"Authorization": "secret-key"},
    )
    trace = client.trace.return_value
    assert trace.update.called and trace.generation.called and file_log.debug.called
    expected = alias if alias == "0123456789abcdef" else None
    for call in (trace.update.call_args, trace.generation.call_args):
        assert call.kwargs["metadata"].get("cache_worker") == expected
    assert "cache_worker" not in repr(file_log.mock_calls)
    assert "cache_worker" not in repr(
        trace.generation.call_args.kwargs.get("usage_details")
    )
    for text in ("example-input", "example-answer"):
        assert (text in repr(trace.update.call_args_list)) == (mode == "false")
        assert (text in repr(trace.generation.mock_calls)) == (mode == "false")
        assert text not in repr(file_log.mock_calls)
    assert "secret-key" not in repr(client.mock_calls)


def test_action_trace_display():
    from core.cortex_api_logger import _trace_display_content

    text = '{"actions":[{"type":"example","payload":{"token":"hidden"}}]}'
    shown = _trace_display_content(text)
    assert shown["actions"][0]["payload"]["token"] == "***"
    for other in ("hello", "{broken", '{"actions":42}', "[1]"):
        assert _trace_display_content(other) == other
