import logging
from types import SimpleNamespace
from typing import Any, cast

import core.cortex_api_logger as cal


def test_cortex_api_logger_noop_when_all_toggles_off(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")

    def _boom_logger():
        raise AssertionError("logger should not be initialized when toggles are off")

    monkeypatch.setattr(cal, "_get_logger", _boom_logger)

    cal.log_cortex_request("test", model="m", payload={"x": 1})
    cal.log_cortex_response("test", model="m", status=200, body={"ok": True})


def test_cortex_api_logger_file_toggle_logs_without_langfuse(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")

    lines = []

    class DummyLogger:
        def debug(self, message: str) -> None:
            lines.append(message)

    monkeypatch.setattr(cal, "_get_logger", lambda: DummyLogger())

    cal.log_cortex_request("test", model="m", payload={"x": 1})
    cal.log_cortex_response("test", model="m", status=200, body={"ok": True})

    assert len(lines) == 2
    assert "REQUEST" in lines[0]
    assert "RESPONSE" in lines[1]
    assert "request_id=" in lines[0]
    assert "request_id=" in lines[1]

    for details, expected in (
        ({"prompt_tokens_details": {"cached_tokens": 0}}, 0),
        ({"prompt_tokens_details": {}, "cache_read_input_tokens": 42}, 42),
        ({"prompt_tokens_details": None}, None),
    ):
        usage = {"prompt_tokens": 100, **details}
        cal.log_cortex_response("test", model="m", status=200, body={}, usage=usage)
        _, normalized = cal._normalize_langfuse_usage(usage)
        assert normalized.get("cache_read_input_tokens") == expected
        if expected is None:
            assert "cache_read=" not in lines[-1]
        else:
            assert f"cache_read={expected}" in lines[-1]


def test_langfuse_full_payload_when_redaction_disabled(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_REDACT_PAYLOADS", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_HEADERS", "true")

    captured = {
        "trace_input": None,
        "generation_input": None,
        "trace_headers": None,
        "generation_headers": None,
    }

    class DummyTrace:
        def update(self, **kwargs):
            if "input" in kwargs:
                captured["trace_input"] = kwargs["input"]
            headers = kwargs.get("metadata", {}).get("headers")
            if headers is not None:
                captured["trace_headers"] = headers

        def generation(self, **kwargs):
            captured["generation_input"] = kwargs.get("input")
            captured["generation_headers"] = kwargs.get("metadata", {}).get("headers")

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            return None

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    payload = {"prompt": "x" * 2000}
    headers = {"Authorization": "Bearer secret", "X-Debug": "1"}
    cal.log_cortex_request("test", model="m", headers=headers, payload=payload)
    cal.log_cortex_response("test", model="m", status=200, body={"ok": True})

    assert captured["trace_input"] == payload
    assert captured["generation_input"] == payload
    assert captured["trace_headers"] == {"Authorization": "***", "X-Debug": "1"}
    assert captured["generation_headers"] == {"Authorization": "***", "X-Debug": "1"}


def test_langfuse_generation_includes_canonical_usage(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true")

    captured: dict[str, object] = {}

    class DummyTrace:
        def update(self, **kwargs):
            captured["trace_metadata"] = kwargs.get("metadata")

        def generation(self, **kwargs):
            captured["generation_kwargs"] = kwargs

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            return None

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    cal.log_cortex_request("gemini_api", model="gemini-2.5-flash", payload={"x": 1})
    cal.log_cortex_response(
        "gemini_api",
        model="gemini-2.5-flash",
        status=200,
        body={"ok": True},
        usage={
            "prompt_tokens": 123,
            "completion_tokens": 45,
            "cache_read_input_tokens": 12,
        },
    )

    generation_kwargs = captured["generation_kwargs"]
    assert isinstance(generation_kwargs, dict)
    generation_kwargs = cast(dict[str, Any], generation_kwargs)
    assert generation_kwargs["usage"] == {"input": 123, "output": 45, "total": 168}
    assert generation_kwargs["usage_details"] == {
        "prompt_tokens": 123,
        "completion_tokens": 45,
        "total_tokens": 168,
        "cache_read_input_tokens": 12,
    }

    trace_metadata = captured["trace_metadata"]
    assert isinstance(trace_metadata, dict)
    trace_metadata = cast(dict[str, Any], trace_metadata)
    assert trace_metadata["usage"] == generation_kwargs["usage_details"]


def test_langfuse_includes_tool_prompt_metadata(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true")

    captured: dict[str, Any] = {}

    class DummyTrace:
        def update(self, **kwargs):
            if "input" in kwargs:
                captured["request_metadata"] = kwargs.get("metadata")
            if "output" in kwargs:
                captured["response_metadata"] = kwargs.get("metadata")

        def generation(self, **kwargs):
            captured["generation_metadata"] = kwargs.get("metadata")

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            return None

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    payload = {
        "messages": [{"role": "user", "content": "ping"}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "send_message",
                    "description": "Send a reply",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "update_emotion_state",
                    "description": "Update emotion state",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ],
        "tool_choice": {"type": "function", "function": {"name": "send_message"}},
    }

    cal.log_cortex_request("test", model="m", payload=payload)
    cal.log_cortex_response("test", model="m", status=200, body={"ok": True})

    request_metadata = captured["request_metadata"]
    assert isinstance(request_metadata, dict)
    request_metadata = cast(dict[str, Any], request_metadata)
    assert request_metadata["tool_declaration_count"] == 2
    assert request_metadata["tool_prompt_size_chars"] > 0

    response_metadata = captured["response_metadata"]
    assert isinstance(response_metadata, dict)
    response_metadata = cast(dict[str, Any], response_metadata)
    assert response_metadata["tool_declaration_count"] == 2
    assert (
        response_metadata["tool_prompt_size_chars"]
        == request_metadata["tool_prompt_size_chars"]
    )

    generation_metadata = captured["generation_metadata"]
    assert isinstance(generation_metadata, dict)
    generation_metadata = cast(dict[str, Any], generation_metadata)
    assert generation_metadata["tool_declaration_count"] == 2
    assert (
        generation_metadata["tool_prompt_size_chars"]
        == request_metadata["tool_prompt_size_chars"]
    )


def test_pop_langfuse_request_does_not_pop_unrelated_engine() -> None:
    token = cal._langfuse_ctx.set(
        [
            {
                "request_id": "req-openrouter",
                "trace": object(),
                "engine": "openrouter",
                "model": "m1",
                "url": "",
                "headers": None,
                "input_payload": {},
                "started_at_monotonic": 1.0,
            },
            {
                "request_id": "req-gemini",
                "trace": object(),
                "engine": "gemini:gemini",
                "model": "m2",
                "url": "",
                "headers": None,
                "input_payload": {},
                "started_at_monotonic": 2.0,
            },
        ]
    )
    try:
        popped = cal._pop_langfuse_request(engine="gemini:gemini", model="wrong-model")
        assert popped is not None
        assert popped["request_id"] == "req-gemini"

        remaining = cal._langfuse_ctx.get()
        assert len(remaining) == 1
        assert remaining[0]["request_id"] == "req-openrouter"

        unmatched = cal._pop_langfuse_request(engine="anthropic", model="x")
        assert unmatched is None
        assert cal._langfuse_ctx.get()[0]["request_id"] == "req-openrouter"
    finally:
        cal._langfuse_ctx.reset(token)


def test_langfuse_uses_placeholder_output_for_empty_body(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true")

    captured = {"trace_output": None, "generation_output": None}

    class DummyTrace:
        def update(self, **kwargs):
            if "output" in kwargs:
                captured["trace_output"] = kwargs["output"]

        def generation(self, **kwargs):
            captured["generation_output"] = kwargs.get("output")

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            return None

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    cal.log_cortex_request("test", model="m", payload={"x": 1})
    cal.log_cortex_response("test", model="m", status=200, body=None)

    expected = {"empty_response": True, "reason": "body_none"}
    assert captured["trace_output"] == expected
    assert captured["generation_output"] == expected


def test_langfuse_wraps_error_output_when_body_missing(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true")

    captured = {"trace_output": None, "generation_output": None}

    class DummyTrace:
        def update(self, **kwargs):
            if "output" in kwargs:
                captured["trace_output"] = kwargs["output"]

        def generation(self, **kwargs):
            captured["generation_output"] = kwargs.get("output")

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            return None

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    cal.log_cortex_request("test", model="m", payload={"x": 1})
    cal.log_cortex_response("test", model="m", status=429, error="rate limited")

    expected = {"error": "rate limited", "status": 429}
    assert captured["trace_output"] == expected
    assert captured["generation_output"] == expected


def test_get_langfuse_client_logs_warning_once_on_init_failure(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")

    warnings = []

    class DummyLogger:
        def warning(self, message: str, *args, **kwargs) -> None:
            if args:
                message = message % args
            warnings.append(message)

    def _raise_import_error(_name: str):
        raise RuntimeError("import boom")

    monkeypatch.setattr(cal, "_get_runtime_logger", lambda: DummyLogger())
    monkeypatch.setattr(cal, "import_module", _raise_import_error)
    monkeypatch.setattr(cal, "_langfuse_client", None)
    cal._langfuse_warning_keys.clear()

    assert cal._get_langfuse_client() is None
    assert cal._get_langfuse_client() is None

    assert len(warnings) == 1
    assert "Failed to initialize Langfuse client" in warnings[0]


def test_log_cortex_response_logs_warning_once_on_flush_failure(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")

    warnings = []
    flush_enabled = {"value": False}

    class DummyLogger:
        def warning(self, message: str, *args, **kwargs) -> None:
            if args:
                message = message % args
            warnings.append(message)

    class DummyTrace:
        def update(self, **kwargs):
            return None

        def generation(self, **kwargs):
            return None

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            raise RuntimeError("flush boom")

    client = DummyClient()
    monkeypatch.setattr(cal, "_get_runtime_logger", lambda: DummyLogger())
    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: client)
    monkeypatch.setattr(
        cal,
        "_langfuse_flush_each_call",
        lambda: bool(flush_enabled["value"]),
    )
    cal._langfuse_warning_keys.clear()

    cal.log_cortex_request("test", model="m", payload={"x": 1})
    flush_enabled["value"] = True
    cal.log_cortex_response("test", model="m", status=200, body={"ok": True})
    flush_enabled["value"] = False
    cal.log_cortex_request("test", model="m", payload={"x": 2})
    flush_enabled["value"] = True
    cal.log_cortex_response("test", model="m", status=200, body={"ok": True})

    assert len(warnings) == 1
    assert "Failed to flush Langfuse client after cortex API call" in warnings[0]


def test_log_cortex_request_flushes_when_enabled(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("LANGFUSE_FLUSH_EACH_CALL", "true")

    flush_calls: list[str] = []

    class DummyTrace:
        def update(self, **kwargs):
            return None

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            flush_calls.append("flush")

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    cal.log_cortex_request("test", model="m", payload={"x": 1})

    assert flush_calls == ["flush"]


def test_log_cortex_request_logs_warning_once_on_flush_failure(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("LANGFUSE_FLUSH_EACH_CALL", "true")

    warnings = []

    class DummyLogger:
        def warning(self, message: str, *args, **kwargs) -> None:
            if args:
                message = message % args
            warnings.append(message)

    class DummyTrace:
        def update(self, **kwargs):
            return None

    class DummyClient:
        def trace(self, **kwargs):
            return DummyTrace()

        def flush(self):
            raise RuntimeError("flush boom")

    monkeypatch.setattr(cal, "_get_runtime_logger", lambda: DummyLogger())
    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())
    cal._langfuse_warning_keys.clear()

    cal.log_cortex_request("test", model="m", payload={"x": 1})
    cal.log_cortex_request("test", model="m", payload={"x": 2})

    assert len(warnings) == 1
    assert "Failed to flush Langfuse client after cortex API request" in warnings[0]


def test_langfuse_sdk_diagnostic_handler_forwards_sdk_errors(monkeypatch):
    captured = []

    class DummyLogger:
        def warning(self, message: str, *args, **kwargs) -> None:
            captured.append((message, args, kwargs))

    monkeypatch.setattr(cal, "_get_runtime_logger", lambda: DummyLogger())
    handler = cal._LangfuseSdkDiagnosticHandler()
    record = logging.LogRecord(
        name="langfuse",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="API errors occurred: %s",
        args=("HTTP 400",),
        exc_info=None,
    )

    handler.emit(record)

    assert len(captured) == 1
    assert captured[0][0] == "[langfuse-sdk:%s] %s"
    assert captured[0][1] == ("langfuse", "API errors occurred: HTTP 400")


def test_langfuse_http_response_hook_reports_batch_errors_without_payload(
    monkeypatch,
):
    captured = []

    class DummyLogger:
        def warning(self, message: str, *args, **kwargs) -> None:
            captured.append((message, args, kwargs))

    monkeypatch.setattr(cal, "_get_runtime_logger", lambda: DummyLogger())
    response = SimpleNamespace(
        status_code=207,
        url=SimpleNamespace(path="/api/public/ingestion"),
        text='{"errors":[{"status":400,"message":"bad event"}]}',
    )

    cal._langfuse_http_response_hook(response)

    assert len(captured) == 1
    assert captured[0][0] == (
        "[langfuse-sdk] HTTP delivery response status=%s path=%s body=%s"
    )
    assert captured[0][1][0:2] == (207, "/api/public/ingestion")
    assert '"status": 400' in captured[0][1][2]


def test_langfuse_turn_context_sets_user_session_tags_and_version(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")
    monkeypatch.setenv("CORTEX_LANGFUSE_CAPTURE_GENERATIONS", "true")
    monkeypatch.setenv("SYNTH_VERSION", "1.2.3")

    captured: dict[str, Any] = {}

    class DummyTrace:
        def update(self, **kwargs):
            return None

        def generation(self, **kwargs):
            captured["generation_kwargs"] = kwargs

    class DummyClient:
        def trace(self, **kwargs):
            captured["trace_kwargs"] = kwargs
            return DummyTrace()

        def flush(self):
            return None

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    cal.set_langfuse_turn_context(
        {
            "user_id": "Scar",
            "username": "Scar",
            "usertag": "scar",
            "interface_path": "telegram_bot/5208932647",
            "interface_name": "telegram_bot",
            "chat_type": "dm",
            "scope": "local",
            "mode": "chat",
            "input_source": "text",
        }
    )
    try:
        cal.log_cortex_request(
            "test",
            model="m",
            payload={
                "messages": [{"role": "user", "content": "hi"}],
                "temperature": 0.7,
                "max_tokens": 256,
            },
        )
        cal.log_cortex_response("test", model="m", status=200, body={"ok": True})
    finally:
        cal.set_langfuse_turn_context(None)

    trace_kwargs = cast(dict[str, Any], captured["trace_kwargs"])
    assert trace_kwargs["session_id"] == "chat:telegram_bot/5208932647"
    assert trace_kwargs["user_id"] == "Scar"
    assert trace_kwargs["version"] == "1.2.3"
    assert "engine:test" in trace_kwargs["tags"]
    assert "interface:telegram_bot" in trace_kwargs["tags"]
    assert "mode:chat" in trace_kwargs["tags"]
    assert trace_kwargs["metadata"]["interface_path"] == "telegram_bot/5208932647"
    assert trace_kwargs["metadata"]["chat_type"] == "dm"

    generation_kwargs = cast(dict[str, Any], captured["generation_kwargs"])
    assert generation_kwargs["model_parameters"] == {
        "temperature": 0.7,
        "max_tokens": 256,
    }


def test_langfuse_turn_context_fallback_without_context(monkeypatch):
    monkeypatch.setenv("CORTEX_API_LOG_ENABLED", "false")
    monkeypatch.setenv("CORTEX_LANGFUSE_ENABLED", "true")

    captured: dict[str, Any] = {}

    class DummyTrace:
        def update(self, **kwargs):
            return None

    class DummyClient:
        def trace(self, **kwargs):
            captured["trace_kwargs"] = kwargs
            return DummyTrace()

        def flush(self):
            return None

    monkeypatch.setattr(cal, "_get_langfuse_client", lambda: DummyClient())

    cal.set_langfuse_turn_context(None)
    cal.log_cortex_request("test", model="m", payload={"x": 1})

    trace_kwargs = cast(dict[str, Any], captured["trace_kwargs"])
    assert trace_kwargs["session_id"].startswith("test:")
    assert trace_kwargs["user_id"] is None
    assert "engine:test" in trace_kwargs["tags"]
