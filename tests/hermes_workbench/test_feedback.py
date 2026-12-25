"""T4 — narrow advisory action safety, dispatch re-checks and settings registry.

All dispatch goes to the in-process loopback broker fixture. No live env, DB,
LLM, MCP, shell or network destination is used.
"""

from __future__ import annotations

import pytest

from helpers import (
    CARD_ID_1,
    TEST_TOKEN,
    make_card,
    make_message,
)

BASE_NOW = 1_800_000_000.0


@pytest.fixture
def clock(hw_module, monkeypatch):
    state = {"now": BASE_NOW}
    monkeypatch.setattr(hw_module, "_now_ts", lambda: state["now"])
    return state


@pytest.fixture(autouse=True)
def action_catalog(monkeypatch):
    """Declare hermes_feedback as a low-security action in the action block."""
    import core.core_initializer as ci

    saved = ci.core_initializer.actions_block
    ci.core_initializer.actions_block = {
        "available_actions": {
            "hermes_feedback": {
                "security_level": "low",
                "scope": "core",
            }
        }
    }
    try:
        yield ci.core_initializer
    finally:
        ci.core_initializer.actions_block = saved


def _seed(broker, now: float, **overrides) -> dict:
    expires_at = overrides.pop("expires_at", now + 3600)
    updated_at = overrides.pop("updated_at", now - 60)
    card = make_card(
        work_id=CARD_ID_1,
        revision=3,
        updated_at=updated_at,
        expires_at=expires_at,
        now=now,
        **overrides,
    )
    broker.snapshot_items = [card]
    return card


def _valid_payload(**overrides) -> dict:
    payload = {
        "work_id": CARD_ID_1,
        "revision": 3,
        "observation": "Ground looks brighter with bloom off",
        "suggested_check": "Compare the same ground patch with bloom disabled",
    }
    payload.update(overrides)
    return payload


def _owner_context(path: str = "telegram_bot/555") -> dict:
    return {
        "interface": "telegram_bot",
        "interface_path": path,
        "from_cortex": True,
    }


async def _dispatch(
    plugin,
    payload,
    *,
    message=None,
    context=None,
):
    action = {"type": "hermes_feedback", "payload": payload}
    msg = message if message is not None else make_message()
    ctx = context if context is not None else _owner_context()
    return await plugin.execute_action(action, ctx, None, msg)


async def test_action_catalog_only_when_advisory_enabled(
    plugin, broker, settings, enable_all
):
    # Defaults: off -> no action at all.
    assert plugin.get_supported_actions() == {}
    assert plugin.get_supported_action_types() == ["static_inject"]

    settings["HERMES_WORKBENCH_ENABLED"] = True
    assert plugin.get_supported_actions() == {}
    assert plugin.get_supported_action_types() == ["static_inject"]

    # Advisory on but no valid token -> still withheld (fail closed).
    settings["HERMES_WORKBENCH_ADVISORY_ENABLED"] = True
    settings["HERMES_WORKBENCH_BROKER_TOKEN"] = ""
    assert plugin.get_supported_actions() == {}
    settings["HERMES_WORKBENCH_BROKER_TOKEN"] = "short"
    assert plugin.get_supported_actions() == {}

    settings["HERMES_WORKBENCH_BROKER_TOKEN"] = TEST_TOKEN
    actions = plugin.get_supported_actions()
    assert set(actions.keys()) == {"hermes_feedback"}
    assert "hermes_feedback" in plugin.get_supported_action_types()
    schema = actions["hermes_feedback"]
    assert schema["security_level"] == "low"
    assert schema["scope"] == "core"
    assert "external_effects" not in schema
    assert set(schema["schema"]["required"]) == {"work_id", "revision", "observation"}
    assert set(schema["schema"]["properties"].keys()) == {
        "work_id",
        "revision",
        "observation",
        "suggested_check",
    }
    assert schema["brief"] and schema["description"]
    assert plugin.get_prompt_instructions("hermes_feedback")
    assert plugin.get_prompt_instructions("something_else") == {}


async def test_settings_are_registered_in_variables_registry(settings):
    from core.variables_engine import exposed_vars

    expected_defaults = {
        "HERMES_WORKBENCH_ENABLED": False,
        "HERMES_WORKBENCH_ADVISORY_ENABLED": False,
        "HERMES_WORKBENCH_REVIEW_ENABLED": False,
        "HERMES_WORKBENCH_BROKER_TOKEN": "",
        "HERMES_WORKBENCH_BROKER_PORT": 41837,
        "HERMES_WORKBENCH_BROKER_TIMEOUT": 0.4,
        "HERMES_WORKBENCH_OPT_IN_PATHS": "",
    }
    for key, default in expected_defaults.items():
        definition = exposed_vars.get_definition(key)
        assert definition is not None, key
        assert definition.component == "hermes_workbench"
        assert definition.default == default
    token_def = exposed_vars.get_definition("HERMES_WORKBENCH_BROKER_TOKEN")
    assert token_def is not None and token_def.ui_type == "password"
    assert token_def.scope == "plugins"


async def test_feedback_dispatches_to_broker_from_verified_private_owner(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    _seed(broker, clock["now"])
    result = await _dispatch(plugin, _valid_payload())

    assert result["success"] is True
    assert result["status"] == "queued"
    assert result["origin"] == "owner_chat"
    assert result["note_id"] == __import__("hashlib").sha256(b"note-1").hexdigest()
    assert len(broker.feedback_requests) == 1
    sent = broker.feedback_requests[0]
    # Exact contract keys only: no route, profile, instance or session.
    assert set(sent.keys()) == {
        "work_id",
        "revision",
        "observation",
        "suggested_check",
    }
    assert sent["work_id"] == CARD_ID_1
    assert sent["revision"] == 3
    assert sent["observation"] == "Ground looks brighter with bloom off"
    assert broker.feedback_auth == [f"Bearer {TEST_TOKEN}"]
    # Snapshot was re-read for the current revision check before feedback.
    assert broker.snapshot_requests


async def test_feedback_allowed_from_private_work_review_beat(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    _seed(broker, clock["now"])
    context = {
        "interface": "grillo",
        "interface_path": "grillo/-1",
        "grillo_beat": True,
        "beat_type": "work_review",
        "workbench_review": True,
        "from_cortex": True,
    }
    message = make_message(
        interface_path="grillo/-1", chat_type="internal", user_id=-1
    )
    result = await _dispatch(plugin, _valid_payload(), message=message, context=context)
    assert result["success"] is True
    assert result["origin"] == "work_review"
    assert len(broker.feedback_requests) == 1


async def test_feedback_rejects_unverified_or_wrong_origins(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    _seed(broker, clock["now"])

    cases = [
        # Group chat even with trainer id.
        (make_message(chat_type="group"), _owner_context()),
        # DM with non-trainer sender.
        (make_message(user_id=999), _owner_context()),
        # Private path that is not in the opt-in list.
        (
            make_message(interface_path="telegram_bot/556", user_id=555),
            _owner_context("telegram_bot/556"),
        ),
        # Grillo-beat metadata without the work_review marker.
        (make_message(), {**_owner_context(), "grillo_beat": True}),
        # Other beat type cannot use the review origin either.
        (
            make_message(),
            {
                "interface": "grillo",
                "interface_path": "grillo/-1",
                "grillo_beat": True,
                "beat_type": "observer",
                "workbench_review": True,
                "from_cortex": True,
            },
        ),
        # No original message at all.
        (None, _owner_context()),
    ]
    for message, context in cases:
        action = {"type": "hermes_feedback", "payload": _valid_payload()}
        result = await plugin.execute_action(action, context, None, message)
        assert result["success"] is False
        assert result["error"] == "unverified_origin", (context, result)
    assert broker.feedback_requests == []

    # Review-origin rejected when review mode is off.
    settings["HERMES_WORKBENCH_REVIEW_ENABLED"] = False
    review_context = {
        "interface": "grillo",
        "interface_path": "grillo/-1",
        "grillo_beat": True,
        "beat_type": "work_review",
        "workbench_review": True,
        "from_cortex": True,
    }
    result = await _dispatch(
        plugin,
        _valid_payload(),
        message=make_message(interface_path="grillo/-1", chat_type="internal", user_id=-1),
        context=review_context,
    )
    assert result == {"success": False, "error": "unverified_origin"}

    # Advisory disabled rejects before anything else.
    settings["HERMES_WORKBENCH_ADVISORY_ENABLED"] = False
    result = await _dispatch(plugin, _valid_payload())
    assert result == {"success": False, "error": "advisory_disabled"}
    assert broker.feedback_requests == []


async def test_feedback_rechecks_current_revision_expiry_and_unknown_work(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    _seed(broker, clock["now"])

    stale = await _dispatch(plugin, _valid_payload(revision=2))
    assert stale == {"success": False, "error": "stale_revision"}
    assert broker.feedback_requests == []

    unknown = await _dispatch(plugin, _valid_payload(work_id="9" * 32))
    assert unknown == {"success": False, "error": "unknown_work_item"}
    assert broker.feedback_requests == []

    # Expired card is refused even though it was still present in snapshot.
    _seed(broker, clock["now"], expires_at=clock["now"] - 1)
    expired = await _dispatch(plugin, _valid_payload())
    assert expired == {"success": False, "error": "expired"}
    assert broker.feedback_requests == []

    # Broker unavailable during the dispatch-time snapshot refresh: fail closed.
    _seed(broker, clock["now"])
    broker.fail_snapshot = True
    down = await _dispatch(plugin, _valid_payload())
    assert down == {"success": False, "error": "broker_unavailable"}
    assert broker.feedback_requests == []


@pytest.mark.parametrize(
    "overrides, expected_error",
    [
        ({"observation": ""}, "invalid_payload"),
        ({"observation": "x" * 241}, "invalid_payload"),
        ({"observation": "see https://evil.example/x"}, "invalid_payload"),
        ({"observation": "C:\\secret\\file.txt"}, "invalid_payload"),
        ({"observation": "line one\nline two"}, "invalid_payload"),
        ({"suggested_check": "token: abcdef"}, "invalid_payload"),
        ({"suggested_check": "y" * 201}, "invalid_payload"),
        ({"route": "model-chosen"}, "unexpected_fields"),
        ({"profile": "default"}, "unexpected_fields"),
        ({"intent": "advise"}, "unexpected_fields"),
        ({"interface_path": "telegram_bot/555"}, "unexpected_fields"),
        ({"revision": "3"}, "invalid_payload"),
        ({"revision": 0}, "invalid_payload"),
        ({"revision": True}, "invalid_payload"),
        ({"work_id": "abcdefghijklmnop"}, "invalid_work_id"),
        ({"work_id": "a" * 48}, "invalid_work_id"),
        ({"work_id": "g" * 32}, "invalid_work_id"),
        ({"observation": None}, "invalid_payload"),
    ],
)
async def test_feedback_rejects_bad_payloads_without_calling_broker(
    plugin, broker, settings, enable_all, clock, overrides, expected_error
):
    enable_all()
    settings["HERMES_WORKBENCH_FEEDBACK_COOLDOWN_SECONDS"] = 0
    _seed(broker, clock["now"])
    result = await _dispatch(plugin, _valid_payload(**overrides))
    assert result == {"success": False, "error": expected_error}
    assert broker.feedback_requests == []


async def test_feedback_rejects_extra_fields_and_non_dict_payload(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    _seed(broker, clock["now"])
    assert await _dispatch(plugin, "not-a-dict") == {
        "success": False,
        "error": "invalid_payload",
    }
    assert broker.feedback_requests == []


async def test_feedback_rate_limit_and_success_after_window(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    settings["HERMES_WORKBENCH_FEEDBACK_COOLDOWN_SECONDS"] = 60
    _seed(broker, clock["now"])

    first = await _dispatch(plugin, _valid_payload(observation="First observation"))
    assert first["success"] is True
    assert len(broker.feedback_requests) == 1

    second = await _dispatch(
        plugin, _valid_payload(observation="Second observation")
    )
    assert second == {"success": False, "error": "rate_limited"}
    assert len(broker.feedback_requests) == 1

    clock["now"] += 61
    third = await _dispatch(
        plugin, _valid_payload(observation="Second observation")
    )
    assert third["success"] is True
    assert len(broker.feedback_requests) == 2


async def test_feedback_deduplicates_same_finding(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    settings["HERMES_WORKBENCH_FEEDBACK_COOLDOWN_SECONDS"] = 0
    _seed(broker, clock["now"])

    payload = _valid_payload(observation="Same observation")
    assert (await _dispatch(plugin, payload))["success"] is True
    again = await _dispatch(plugin, payload)
    assert again == {"success": False, "error": "duplicate_finding"}
    assert len(broker.feedback_requests) == 1

    different = await _dispatch(
        plugin, _valid_payload(observation="A genuinely different observation")
    )
    assert different["success"] is True
    assert len(broker.feedback_requests) == 2


async def test_feedback_broker_down_on_send_fails_closed(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    _seed(broker, clock["now"])
    broker.fail_feedback = True
    result = await _dispatch(plugin, _valid_payload())
    assert result == {"success": False, "error": "broker_unavailable"}
    # The request was attempted once; the broker answered 503 and nothing was
    # reported as queued locally.
    assert len(broker.feedback_requests) == 1
    assert plugin._last_feedback_ts is None


async def test_feedback_action_safety_gate_rechecked_at_dispatch(
    plugin, broker, settings, enable_all, clock, action_catalog
):
    enable_all()
    _seed(broker, clock["now"])

    # Declared high security + suggest autonomy => action safety blocks it even
    # though the plugin's own checks would pass.
    action_catalog.actions_block = {
        "available_actions": {"hermes_feedback": {"security_level": "high"}}
    }
    result = await _dispatch(plugin, _valid_payload())
    assert result == {"success": False, "error": "action_not_allowed"}
    assert broker.feedback_requests == []

    # Payload safe=False is blocked regardless of declared level.
    action_catalog.actions_block = {
        "available_actions": {"hermes_feedback": {"security_level": "low"}}
    }
    action = {
        "type": "hermes_feedback",
        "payload": _valid_payload(),
        "safe": False,
    }
    result = await plugin.execute_action(
        action, _owner_context(), None, make_message()
    )
    assert result == {"success": False, "error": "action_not_allowed"}
    assert broker.feedback_requests == []


async def test_feedback_rejects_unknown_action_type(
    plugin, broker, settings, enable_all, clock
):
    enable_all()
    _seed(broker, clock["now"])
    result = await plugin.execute_action(
        {"type": "send_message", "payload": {"text": "hi"}},
        _owner_context(),
        None,
        make_message(),
    )
    assert result == {"success": False, "error": "unsupported_action"}
    assert broker.feedback_requests == []
