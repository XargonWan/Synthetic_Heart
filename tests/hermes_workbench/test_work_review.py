"""T3 — change-only, low-priority, private work_review beat under Grillo FAST.

Uses an in-process loopback broker fixture and intercepted enqueue/action hooks.
No live env, DB or LLM is touched.
"""

from __future__ import annotations

import pytest

from helpers import (
    CARD_ID_1,
    CARD_ID_2,
    CARD_ID_3,
    make_card,
    make_message,
)


@pytest.fixture
def hooks(monkeypatch):
    """Intercept enqueue + activity log; keep all LLM dispatch offline."""
    import core.message_queue as mq
    import plugins.grillo.grillo_impl as grillo_impl

    calls: list[dict] = []

    async def fake_enqueue(
        bot,
        message,
        context_memory=None,
        history_scope=None,
        interface_id=None,
        original_message=None,
        priority=None,
    ):
        calls.append(
            {
                "bot": bot,
                "message": message,
                "context_memory": context_memory,
                "history_scope": history_scope,
                "interface_id": interface_id,
                "priority": priority,
            }
        )

    async def fake_activity(cls, *, beat_type, prompt_text, metadata=None):
        return 42

    monkeypatch.setattr(mq, "enqueue_low_priority", fake_enqueue)
    monkeypatch.setattr(
        grillo_impl.GrilloPlugin, "create_activity_log", classmethod(fake_activity)
    )
    return calls


def _one_card(broker, **overrides):
    now = overrides.pop("now", 1_000_000.0)
    updated_at = overrides.pop("updated_at", now - 3600)
    card = make_card(
        work_id=CARD_ID_1,
        revision=1,
        updated_at=updated_at,
        expires_at=now + 100000,
        now=now,
        **overrides,
    )
    broker.snapshot_items = [card]
    return now


async def test_work_review_disabled_by_default(plugin, broker, hooks):
    result = await plugin.run_review(now=1_000_000.0)
    assert result == {"status": "skipped", "reason": "disabled"}
    assert hooks == []


async def test_no_change_means_no_beat(plugin, broker, hooks, enable_all):
    enable_all()
    broker.snapshot_items = []
    result = await plugin.run_review(now=1_000_000.0)
    assert result["status"] == "skipped"
    assert result["reason"] == "no_changes"
    assert hooks == []
    assert plugin._last_review_ts is None


async def test_quiet_period_coalesces_and_then_one_beat(
    plugin, broker, hooks, settings, enable_all
):
    enable_all()
    settings["HERMES_WORKBENCH_REVIEW_COOLDOWN_SECONDS"] = 0
    now = _one_card(broker, updated_at=1_000_000.0 - 300)  # only 5 min old

    result = await plugin.run_review(now=now)
    assert result == {"status": "skipped", "reason": "quiet_period"}
    assert hooks == []

    result = await plugin.run_review(now=now + 1200)  # now 25 min old
    assert result["status"] == "skipped"  # still inside 30-min quiet window
    assert hooks == []

    result = await plugin.run_review(now=now + 1600)  # now 31.6 min old
    assert result["status"] == "ok"
    assert result["items"] == 1
    assert len(hooks) == 1
    assert hooks[0]["context_memory"]["beat_type"] == "work_review"
    # Unchanged snapshot afterwards creates no second beat.
    result = await plugin.run_review(now=now + 1700)
    assert result["status"] == "skipped"
    assert len(hooks) == 1


async def test_changed_revision_only_and_stale_revisions_skipped(
    plugin, broker, hooks, settings, enable_all
):
    enable_all()
    settings["HERMES_WORKBENCH_REVIEW_QUIET_SECONDS"] = 0
    settings["HERMES_WORKBENCH_REVIEW_COOLDOWN_SECONDS"] = 0
    now = 1_000_000.0
    broker.snapshot_items = [
        make_card(
            work_id=CARD_ID_1,
            revision=1,
            updated_at=now - 10,
            expires_at=now + 10000,
            now=now,
        )
    ]
    assert (await plugin.run_review(now=now))["status"] == "ok"
    assert len(hooks) == 1

    # Same snapshot -> already considered, no beat.
    assert (await plugin.run_review(now=now + 1))["reason"] == "no_changes"
    assert len(hooks) == 1

    # New revision -> one new beat.
    broker.snapshot_items = [
        make_card(
            work_id=CARD_ID_1,
            revision=2,
            updated_at=now + 2,
            expires_at=now + 10000,
            now=now + 2,
        )
    ]
    assert (await plugin.run_review(now=now + 3))["status"] == "ok"
    assert len(hooks) == 2

    # A stale/out-of-order lower revision is never reviewed again.
    broker.snapshot_items = [
        make_card(
            work_id=CARD_ID_1,
            revision=1,
            updated_at=now + 4,
            expires_at=now + 10000,
            now=now + 4,
        )
    ]
    assert (await plugin.run_review(now=now + 5))["reason"] == "no_changes"
    assert len(hooks) == 2

    # A card whose feedback is already queued/presented is considered and skipped.
    broker.snapshot_items = [
        make_card(
            work_id=CARD_ID_2,
            revision=1,
            feedback_status="queued",
            updated_at=now - 10,
            expires_at=now + 10000,
            now=now + 5,
        )
    ]
    assert (await plugin.run_review(now=now + 6))["reason"] == "no_changes"
    assert len(hooks) == 2
    assert (CARD_ID_2, 1) in plugin._review_seen


async def test_global_cooldown_batches_later_changes(
    plugin, broker, hooks, settings, enable_all
):
    enable_all()
    settings["HERMES_WORKBENCH_REVIEW_QUIET_SECONDS"] = 0
    settings["HERMES_WORKBENCH_REVIEW_COOLDOWN_SECONDS"] = 1800
    base = 1_000_000.0
    _one_card(broker, now=base)
    assert (await plugin.run_review(now=base))["status"] == "ok"
    assert len(hooks) == 1

    # New work arrives 60s later: still inside the 30-minute global cooldown.
    broker.snapshot_items.append(
        make_card(
            work_id=CARD_ID_2,
            revision=1,
            profile="default",
            updated_at=base + 60,
            expires_at=base + 100000,
            now=base + 60,
        )
    )
    assert (await plugin.run_review(now=base + 120))["reason"] == "cooldown"
    assert len(hooks) == 1

    assert (await plugin.run_review(now=base + 1801))["status"] == "ok"
    assert len(hooks) == 2
    assert plugin._review_seen == {(CARD_ID_1, 1), (CARD_ID_2, 1)}


async def test_batches_profiles_with_restricted_background_context(
    plugin, broker, hooks, settings, enable_all
):
    enable_all()
    settings["HERMES_WORKBENCH_REVIEW_QUIET_SECONDS"] = 0
    settings["HERMES_WORKBENCH_REVIEW_COOLDOWN_SECONDS"] = 0
    now = 1_000_000.0
    broker.snapshot_items = [
        make_card(
            work_id=CARD_ID_1,
            revision=3,
            profile="workshop",
            updated_at=now - 10,
            expires_at=now + 10000,
            now=now,
        ),
        make_card(
            work_id=CARD_ID_2,
            revision=2,
            profile="default",
            updated_at=now - 20,
            expires_at=now + 10000,
            now=now,
        ),
        make_card(
            work_id=CARD_ID_3,
            revision=5,
            profile="sidekick",
            updated_at=now - 30,
            expires_at=now + 10000,
            now=now,
        ),
    ]
    result = await plugin.run_review(now=now)
    assert result["status"] == "ok"
    assert result["items"] == 3
    assert result["activity_log_id"] == 42
    assert len(hooks) == 1

    call = hooks[0]
    assert call["interface_id"] == "grillo"
    assert call["priority"] == 2  # core.message_queue.PRIORITY_BACKGROUND
    assert call["bot"] is None
    message = call["message"]
    assert message.chat_id == -1
    assert message.from_user.full_name == "G.R.I.L.L.O."

    ctx = call["context_memory"]
    assert ctx["grillo_beat"] is True
    assert ctx["beat_type"] == "work_review"
    assert ctx["allowed_action_types"] == ["hermes_feedback"]
    assert ctx["skip_history"] is True
    assert ctx["workbench_review"] is True

    prompt = message.text
    for expected in (CARD_ID_1, CARD_ID_2, CARD_ID_3, "workshop", "default", "sidekick"):
        assert expected in prompt
    assert "Do NOT message anyone" in prompt
    assert "at most ONE hermes_feedback" in prompt
    assert "no message, shell, drone, agent or other action" in prompt
    assert '{"actions": []}' in prompt
    assert "hermes_feedback" in prompt


async def test_work_review_stays_fast_and_other_actions_are_dropped(monkeypatch):
    from core.agent_router import classify

    # AGENT_ENABLED is on; even with agent_needed, a grillo beat is FAST.
    monkeypatch.setattr(
        "core.agent_router.config_registry",
        type("C", (), {"get_var": lambda *a, **k: True})(),
    )
    lane = classify(
        [
            {
                "type": "hermes_feedback",
                "payload": {
                    "work_id": CARD_ID_1,
                    "revision": 3,
                    "observation": "Ground looks bright",
                },
            }
        ],
        context={
            "interface_path": "grillo/-1",
            "grillo_beat": True,
            "beat_type": "work_review",
            "agent_needed": True,
        },
    )
    assert lane == "fast"

    from core.message_chain import _drop_out_of_scope_leaked_actions

    kept = _drop_out_of_scope_leaked_actions(
        [
            {"type": "hermes_feedback", "payload": {}},
            {"type": "send_message", "payload": {"text": "hi"}},
            {"type": "message_telegram_bot", "payload": {"text": "hi"}},
            {"type": "terminal", "payload": {"command": "echo hi"}},
            {"type": "spawn_drone", "payload": {"goal": "x"}},
        ],
        {"allowed_action_types": ["hermes_feedback"]},
    )
    assert [a["type"] for a in kept] == ["hermes_feedback"]


async def test_display_and_review_cursors_are_separate(
    plugin, broker, settings, enable_all, hooks
):
    import time

    enable_all()
    settings["HERMES_WORKBENCH_REVIEW_QUIET_SECONDS"] = 0
    settings["HERMES_WORKBENCH_REVIEW_COOLDOWN_SECONDS"] = 0
    now = time.time()
    broker.snapshot_items = [
        make_card(
            work_id=CARD_ID_1,
            revision=1,
            updated_at=now - 60,
            expires_at=now + 10000,
            now=now,
        )
    ]
    assert await plugin.refresh_snapshot() is True

    # Showing the card sets only the display cursor.
    injection = await plugin.get_static_injection(
        make_message(),
        {"interface": "telegram_bot", "interface_path": "telegram_bot/555"},
    )
    assert "hermes_workbench" in injection
    assert plugin._display_cursor["keys"] == ((CARD_ID_1, 1),)
    assert plugin._review_seen == set()
    assert plugin._review_cursor["keys"] == ()

    # The unseen card is still reviewable; review does not hide it from display.
    assert (await plugin.run_review(now=now))["status"] == "ok"
    assert plugin._review_cursor["keys"] == ((CARD_ID_1, 1),)
    assert len(hooks) == 1
    injection_again = await plugin.get_static_injection(
        make_message(),
        {"interface": "telegram_bot", "interface_path": "telegram_bot/555"},
    )
    assert CARD_ID_1 in injection_again["hermes_workbench"]


async def test_start_and_stop_lifecycle(plugin, broker, settings, enable_all, hooks):
    settings["HERMES_WORKBENCH_REVIEW_INTERVAL_SECONDS"] = 3600
    enable_all()
    broker.snapshot_items = []
    await plugin.start()
    try:
        assert plugin._refresh_task is not None
        assert plugin._review_task is not None
    finally:
        await plugin.stop()
    assert plugin._refresh_task is None
    assert plugin._review_task is None
