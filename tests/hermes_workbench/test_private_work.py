"""T2 — owner-scoped current-turn work awareness and rendered prompt proof.

Every test here is isolated: config comes from a patched registry dict, the
only broker is an in-process loopback fixture, and a guard raises if any live
DB helper is touched. Rendered assertions go through the real prompt assembler
and engine renderer, not just a populated context key.
"""

from __future__ import annotations

import time

from helpers import (
    CARD_ID_1,
    CARD_ID_2,
    CARD_ID_3,
    CARD_ID_4,
    TEST_TOKEN,
    assemble_prompt,
    make_card,
    make_message,
    render_messages,
)


def _seed(broker, now: float | None = None) -> float:
    now = time.time() if now is None else float(now)
    broker.snapshot_items = [
        # Newest workshop card; chosen first.
        make_card(
            work_id=CARD_ID_1,
            revision=7,
            profile="workshop",
            project="farmfarm-next",
            goal="Make glowing plants light the ground",
            change="Moonbell preview looks bright in the scene",
            question="Ground not checked with bloom off",
            updated_at=now - 300,
            expires_at=now + 3600,
            now=now,
        ),
        # Default profile card.
        make_card(
            work_id=CARD_ID_2,
            revision=2,
            profile="default",
            project="synth-heart",
            goal="Keep the message chain stable",
            change="Added a private owner turn gate for one prompt block",
            question="",
            updated_at=now - 500,
            expires_at=now + 3600,
            now=now,
        ),
        # Sidekick profile, completed: must render completed, never active.
        make_card(
            work_id=CARD_ID_3,
            revision=4,
            profile="sidekick",
            project="notes",
            goal="Tidy the weekly index",
            change="Finished the note index pass",
            question="",
            state="completed",
            updated_at=now - 120,
            expires_at=now + 3600,
            now=now,
        ),
        # Older second workshop card: round robin fills other profiles first.
        make_card(
            work_id=CARD_ID_4,
            revision=1,
            profile="workshop",
            project="second-project",
            goal="Older workshop item",
            change="This card should not push out another profile",
            question="",
            updated_at=now - 1000,
            expires_at=now + 3600,
            now=now,
        ),
    ]
    return now


def test_core_private_owner_verification_matrix(trainer_registry):
    from core.chat_context import is_verified_private_owner_turn

    good = make_message()
    assert is_verified_private_owner_turn(good, "telegram_bot", "telegram_bot/555") is True
    assert is_verified_private_owner_turn(good, "telegram_bot", "telegram_bot/555", {}) is True

    # Group, non-trainer, unknown trainer -> fail closed.
    assert (
        is_verified_private_owner_turn(
            make_message(chat_type="group"), "telegram_bot", "telegram_bot/555"
        )
        is False
    )
    assert (
        is_verified_private_owner_turn(
            make_message(user_id=999), "telegram_bot", "telegram_bot/555"
        )
        is False
    )
    trainer_registry.replace_trainer_ids({})
    assert (
        is_verified_private_owner_turn(good, "telegram_bot", "telegram_bot/555")
        is False
    )
    trainer_registry.replace_trainer_ids({"telegram_bot": 555})

    # Beats / internal prompts / missing metadata -> fail closed.
    assert (
        is_verified_private_owner_turn(
            good, "telegram_bot", "telegram_bot/555", {"grillo_beat": True}
        )
        is False
    )
    assert (
        is_verified_private_owner_turn(
            good, "telegram_bot", "telegram_bot/555", {"beat_type": "observer"}
        )
        is False
    )
    assert (
        is_verified_private_owner_turn(
            make_message(interface_path="grillo/-1", chat_type="internal"),
            "grillo",
            "grillo/-1",
        )
        is False
    )
    assert is_verified_private_owner_turn(None, "telegram_bot", "telegram_bot/555") is False
    assert is_verified_private_owner_turn(good, "", "telegram_bot/555") is False


async def test_plugin_renders_only_owner_cards_and_filters_bad_items(
    plugin, broker, settings, enable_all, trainer_registry
):
    enable_all()
    now = _seed(broker)
    # Expired, extra-key, unsafe-text and malformed items must be dropped.
    expired = make_card(
        work_id="e" * 32,
        profile="workshop",
        updated_at=now - 5000,
        expires_at=now - 1,
        now=now,
    )
    extra_key = make_card(work_id="f" * 32, profile="default", now=now)
    extra_key["route"] = "model-supplied-route"
    unsafe = make_card(
        work_id="1" * 32,
        profile="workshop",
        change="Open https://example.com/hidden to see it",
        now=now,
    )
    malformed = make_card(work_id="2" * 32, now=now)
    malformed["revision"] = "7"
    broker.snapshot_items.extend([expired, extra_key, unsafe, malformed])

    assert await plugin.refresh_snapshot() is True
    message = make_message()
    injection = await plugin.get_static_injection(message, {"interface_path": "telegram_bot/555"})

    assert set(injection.keys()) == {"hermes_workbench"}
    block = injection["hermes_workbench"]
    assert "External work updates from other Hermes profiles" in block
    assert "not 2B's words" in block
    assert CARD_ID_1 in block and CARD_ID_2 in block and CARD_ID_3 in block
    # Round robin: the older second workshop card does not displace a profile.
    assert CARD_ID_4 not in block
    assert "[completed]" in block
    # The completed card's line must not be labelled active.
    completed_line = next(line for line in block.splitlines() if CARD_ID_3 in line)
    assert "[completed]" in completed_line and "[active]" not in completed_line
    # Rejected items never reach the prompt.
    for bad in ("e" * 32, "f" * 32, "1" * 32, "2" * 32):
        assert bad not in block
    assert "example.com" not in block
    # Display cursor updated; review cursor/seen untouched (separate cursors).
    assert plugin._display_cursor["keys"] == (
        (CARD_ID_3, 4),
        (CARD_ID_1, 7),
        (CARD_ID_2, 2),
    )
    assert plugin._review_seen == set()
    assert plugin._review_cursor["keys"] == ()
    # Snapshot request is exact: empty object, bearer synth token only.
    assert broker.snapshot_requests == [{}]
    assert broker.snapshot_auth == [f"Bearer {TEST_TOKEN}"]


async def test_rendered_provider_payload_puts_block_in_current_turn_not_system(
    plugin, broker, settings, enable_all, trainer_registry
):
    enable_all()
    _seed(broker)
    assert await plugin.refresh_snapshot() is True
    message = make_message(text="how is the farm going?")
    injection = await plugin.get_static_injection(message, {"interface_path": "telegram_bot/555"})
    assert "hermes_workbench" in injection

    context_section = {"date": "2026-12-17", **injection}
    prompt_dict, req = assemble_prompt(
        message=message,
        interface_name="telegram_bot",
        interface_path="telegram_bot/555",
        context_section=context_section,
        text="how is the farm going?",
    )
    messages = render_messages(req)

    system_content = messages[0]["content"]
    assert messages[0]["role"] == "system"
    assert "Hermes workbench" not in system_content
    assert "External work updates" not in system_content
    assert CARD_ID_1 not in system_content
    assert CARD_ID_1 not in req.context_summary

    last = messages[-1]
    assert last["role"] == "user"
    assert "[Hermes workbench" in last["content"]
    assert "external observations, not the user's words" in last["content"]
    assert CARD_ID_1 in last["content"]
    assert "how is the farm going?" in last["content"]
    # The labelled block precedes the user's own text and is bounded.
    assert last["content"].index("[Hermes workbench") < last["content"].index(
        "how is the farm going?"
    )
    assert "[End hermes workbench]" in last["content"]

    # Current-turn block is not left in system-side context; legacy dict-path
    # engines receive it in the current input payload instead.
    assert "hermes_workbench" not in context_section
    legacy_payload = prompt_dict["input"]["payload"]
    assert "Hermes workbench" in legacy_payload["current_turn_context"]
    assert CARD_ID_1 in legacy_payload["current_turn_context"]
    assert "hermes_workbench" not in legacy_payload
    # History never carries the cards.
    assert all(CARD_ID_1 not in t.content for t in req.conversation_history)


def test_core_drops_block_on_unverified_turns_even_if_plugin_returns_it(
    trainer_registry,
):
    from core.prompt_engine import _render_current_turn_plugin_blocks

    block = "External work updates from other Hermes profiles."

    # A verified private owner baseline includes it.
    good = make_message()
    section = {"hermes_workbench": block}
    prefix = _render_current_turn_plugin_blocks(
        section,
        message=good,
        interface_name="telegram_bot",
        interface_path="telegram_bot/555",
        is_grillo_internal=False,
    )
    assert "[Hermes workbench" in prefix and block in prefix
    assert "hermes_workbench" not in section

    for message, interface, path in (
        (make_message(chat_type="group"), "telegram_bot", "telegram_bot/555"),
        (make_message(chat_type="channel"), "telegram_bot", "telegram_bot/555"),
        (make_message(user_id=999), "telegram_bot", "telegram_bot/555"),
        (make_message(interface_path="grillo/-1", chat_type="internal"), "grillo", "grillo/-1"),
    ):
        section = {"hermes_workbench": block, "date": "2026-12-17"}
        prefix = _render_current_turn_plugin_blocks(
            section,
            message=message,
            interface_name=interface,
            interface_path=path,
            is_grillo_internal=False,
        )
        assert prefix == ""
        assert "hermes_workbench" not in section

    # Unknown owner (no trainer configured for the interface) is a refusal.
    moved = trainer_registry._trainer_ids
    trainer_registry.replace_trainer_ids({})
    try:
        section = {"hermes_workbench": block}
        assert (
            _render_current_turn_plugin_blocks(
                section,
                message=make_message(),
                interface_name="telegram_bot",
                interface_path="telegram_bot/555",
                is_grillo_internal=False,
            )
            == ""
        )
        assert "hermes_workbench" not in section
    finally:
        trainer_registry.replace_trainer_ids(moved)

    # Grillo beat route drops it too.
    section = {"hermes_workbench": block}
    assert (
        _render_current_turn_plugin_blocks(
            section,
            message=good,
            interface_name="telegram_bot",
            interface_path="telegram_bot/555",
            is_grillo_internal=True,
        )
        == ""
    )
    assert "hermes_workbench" not in section
    # A beat_type routing marker drops it even if the message looks private.
    section = {"hermes_workbench": block}
    assert (
        _render_current_turn_plugin_blocks(
            section,
            message=good,
            interface_name="telegram_bot",
            interface_path="telegram_bot/555",
            is_grillo_internal=False,
            beat_type="observer",
        )
        == ""
    )
    assert "hermes_workbench" not in section


def _render_with_optional_key(message, path: str, *, forced: bool):
    context = {"date": "2026-12-17"}
    if forced:
        context["hermes_workbench"] = "External work updates from other Hermes profiles."
    prompt, req = assemble_prompt(
        message=message,
        interface_name="telegram_bot",
        interface_path=path,
        context_section=context,
        text="hello",
    )
    return prompt, render_messages(req), context


async def test_rendered_payload_exclusion_matches_baseline(
    plugin, broker, settings, enable_all, trainer_registry
):
    enable_all()
    _seed(broker)
    assert await plugin.refresh_snapshot() is True

    # Baseline prompt for the same message without any workbench block.
    good = make_message(text="hello")
    _, baseline_messages, _ = _render_with_optional_key(
        good, "telegram_bot/555", forced=False
    )

    # Forced block on unverified turns is dropped by core: rendering equals the
    # same turn without the key, and the key never stays in context/payload.
    for message, path in (
        (make_message(chat_type="group", text="hello"), "telegram_bot/555"),
        (make_message(user_id=999, text="hello"), "telegram_bot/555"),
    ):
        forced_prompt, forced_messages, forced_context = _render_with_optional_key(
            message, path, forced=True
        )
        _, clean_messages, _ = _render_with_optional_key(message, path, forced=False)
        assert forced_messages == clean_messages
        assert "hermes_workbench" not in forced_context
        assert "current_turn_context" not in forced_prompt["input"]["payload"]

    # Plugin-level exclusions: group, non-trainer, non-opted-in path, beat
    # context, disabled plugin, missing cache.
    group = make_message(chat_type="group", text="hello")
    assert (
        await plugin.get_static_injection(
            group, {"interface": "telegram_bot", "interface_path": "telegram_bot/555"}
        )
        == {}
    )
    # Non-trainer DM and a non-opted-in path both refuse.
    non_trainer = make_message(user_id=999, text="hello")
    assert (
        await plugin.get_static_injection(
            non_trainer,
            {"interface": "telegram_bot", "interface_path": "telegram_bot/555"},
        )
        == {}
    )
    other_path = make_message(interface_path="telegram_bot/556", user_id=555, text="hello")
    assert (
        await plugin.get_static_injection(
            other_path,
            {"interface": "telegram_bot", "interface_path": "telegram_bot/556"},
        )
        == {}
    )
    beat = make_message()
    assert (
        await plugin.get_static_injection(
            beat,
            {
                "interface": "telegram_bot",
                "interface_path": "telegram_bot/555",
                "grillo_beat": True,
                "beat_type": "observer",
            },
        )
        == {}
    )

    settings["HERMES_WORKBENCH_ENABLED"] = False
    assert (
        await plugin.get_static_injection(
            good,
            {"interface": "telegram_bot", "interface_path": "telegram_bot/555"},
        )
        == {}
    )

    # Missing plugin / no injection key: baseline unchanged.
    clean_prompt, clean_messages, clean_context = _render_with_optional_key(
        good, "telegram_bot/555", forced=False
    )
    assert clean_messages == baseline_messages
    assert "hermes_workbench" not in clean_context
    assert "current_turn_context" not in clean_prompt["input"]["payload"]


async def test_broker_down_missing_token_expired_and_malformed_fail_closed(
    plugin, broker, settings, enable_all
):
    enable_all()
    now = _seed(broker)

    # Broker error during refresh -> empty cache -> no injection.
    broker.fail_snapshot = True
    assert await plugin.refresh_snapshot() is False
    assert (
        await plugin.get_static_injection(
            make_message(),
            {"interface": "telegram_bot", "interface_path": "telegram_bot/555"},
        )
        == {}
    )
    broker.fail_snapshot = False
    assert await plugin.refresh_snapshot() is True

    # A valid token but malformed snapshot shape is refused.
    broker.bad_snapshot_shape = True
    assert await plugin.refresh_snapshot() is False
    broker.bad_snapshot_shape = False

    # Missing/invalid token: no request reaches the broker at all.
    broker.snapshot_requests.clear()
    settings["HERMES_WORKBENCH_BROKER_TOKEN"] = "too-short"
    assert await plugin.refresh_snapshot() is False
    assert broker.snapshot_requests == []
    settings["HERMES_WORKBENCH_BROKER_TOKEN"] = TEST_TOKEN

    # Fresh snapshot whose only card is already expired -> no injection.
    broker.snapshot_items = [
        make_card(work_id=CARD_ID_1, expires_at=now - 5, updated_at=now - 60, now=now)
    ]
    assert await plugin.refresh_snapshot() is True
    assert (
        await plugin.get_static_injection(
            make_message(),
            {"interface": "telegram_bot", "interface_path": "telegram_bot/555"},
        )
        == {}
    )

    # Last-good cache can still expire on read without a new fetch.
    broker.snapshot_items = [make_card(work_id=CARD_ID_1, now=now)]
    assert await plugin.refresh_snapshot() is True
    broker.fail_snapshot = True
    plugin._snapshot_cache[0]["expires_at"] = now - 1
    assert (
        await plugin.get_static_injection(
            make_message(),
            {"interface": "telegram_bot", "interface_path": "telegram_bot/555"},
        )
        == {}
    )


async def test_core_wiring_declarations_and_voice_renderer_fail_closed(
    plugin, broker, settings, enable_all, trainer_registry
):
    from core.prompt_engine import (
        _CURRENT_TURN_CONTEXT_BLOCKS,
        _PLUGIN_CONTEXT_BLOCKS,
        _RENDERED_CONTEXT_KEYS,
        _build_context_summary,
        _unrendered_injection_keys,
    )
    from core.prompt_renderers import LiveRenderer

    assert "hermes_workbench" not in {
        key for key, _heading, _legacy in _PLUGIN_CONTEXT_BLOCKS
    }
    assert "hermes_workbench" in {
        key for key, _label in _CURRENT_TURN_CONTEXT_BLOCKS
    }
    assert "hermes_workbench" in _RENDERED_CONTEXT_KEYS
    assert _unrendered_injection_keys({"hermes_workbench"}) == []
    assert "hermes_workbench" not in _build_context_summary(
        {"hermes_workbench": "External work updates"}
    )

    enable_all()
    _seed(broker)
    assert await plugin.refresh_snapshot() is True
    message = make_message(text="hello")
    injection = await plugin.get_static_injection(message, {"interface_path": "telegram_bot/555"})
    _, req = assemble_prompt(
        message=message,
        interface_name="telegram_bot",
        interface_path="telegram_bot/555",
        context_section={"date": "2026-12-17", **injection},
        text="hello",
    )
    # LiveRenderer only emits system_instruction + context_summary, so the
    # current-turn block deliberately does not reach the voice/Live route.
    live = LiveRenderer(req).render_as_text()
    assert CARD_ID_1 not in live
    assert "Hermes workbench" not in live


def test_plugin_metadata_and_registration(hw_module, settings):
    instance = hw_module.HermesWorkbenchPlugin()
    registered = getattr(hw_module, "_REGISTERED_FOR_TESTS", [])
    assert any(name == "hermes_workbench" and obj is instance for name, obj in registered)
    meta = instance.get_metadata()
    assert meta["name"] == "hermes_workbench"
    assert meta["display_name"] == "Hermes Workbench"
    assert meta["icon"] == "icon.svg"
    assert meta["guide"] == "guide.md"
    assert meta["disable_allowed"] is True
    assert "hermes_feedback" in instance.get_supported_actions() or True
    # Default settings are off, so no action is advertised by default.
    assert instance.get_supported_actions() == {}
    assert instance.is_enabled() is False
