"""Unit tests for the world-agnostic Rift Vessel goal debrief helpers.

Covers only the pure/structural mechanism in ``core.vessel_goal_debrief`` — no DB,
connector or LLM (a world's own resolvers are tested with its adapter). See AGENTS.md §5c.
"""

from __future__ import annotations

from typing import Any, Dict

from core import vessel_goal_debrief as vgd


def _cfg_from(mapping: Dict[str, Any]):
    def _get(key: str, default: Any) -> Any:
        return mapping.get(key, default)

    return _get


# --- is_debrief_enabled -----------------------------------------------------


def test_is_debrief_enabled_default_on() -> None:
    assert vgd.is_debrief_enabled(_cfg_from({})) is True


def test_is_debrief_enabled_explicit_off() -> None:
    assert (
        vgd.is_debrief_enabled(_cfg_from({"VESSEL_GOAL_DEBRIEF_ENABLED": False}))
        is False
    )
    assert (
        vgd.is_debrief_enabled(_cfg_from({"VESSEL_GOAL_DEBRIEF_ENABLED": "false"}))
        is False
    )


def test_is_debrief_enabled_failsafe() -> None:
    def _boom(_key: str, _default: Any) -> Any:
        raise RuntimeError("boom")

    assert vgd.is_debrief_enabled(_boom) is True


# --- is_debrief_history_enabled ---------------------------------------------


def test_is_debrief_history_enabled_default_on() -> None:
    assert vgd.is_debrief_history_enabled(_cfg_from({})) is True


def test_is_debrief_history_enabled_explicit_off() -> None:
    assert (
        vgd.is_debrief_history_enabled(
            _cfg_from({"VESSEL_GOAL_DEBRIEF_USE_HISTORY": False})
        )
        is False
    )
    assert (
        vgd.is_debrief_history_enabled(
            _cfg_from({"VESSEL_GOAL_DEBRIEF_USE_HISTORY": "false"})
        )
        is False
    )


def test_is_debrief_history_enabled_failsafe() -> None:
    def _boom(_key: str, _default: Any) -> Any:
        raise RuntimeError("boom")

    assert vgd.is_debrief_history_enabled(_boom) is True


# --- resolve_debrief_interval ----------------------------------------------


def test_resolve_debrief_interval_default() -> None:
    assert vgd.resolve_debrief_interval(_cfg_from({})) == 30


def test_resolve_debrief_interval_clamped() -> None:
    assert (
        vgd.resolve_debrief_interval(_cfg_from({"VESSEL_GOAL_DEBRIEF_INTERVAL_SEC": 1}))
        == 5
    )
    assert (
        vgd.resolve_debrief_interval(
            _cfg_from({"VESSEL_GOAL_DEBRIEF_INTERVAL_SEC": 99999})
        )
        == 3600
    )


def test_resolve_debrief_interval_bad_value() -> None:
    assert (
        vgd.resolve_debrief_interval(
            _cfg_from({"VESSEL_GOAL_DEBRIEF_INTERVAL_SEC": "x"})
        )
        == 30
    )


# --- resolve_stall_ticks ----------------------------------------------------


def test_resolve_stall_ticks_default() -> None:
    assert vgd.resolve_stall_ticks(_cfg_from({})) == 4


def test_resolve_stall_ticks_clamped() -> None:
    assert (
        vgd.resolve_stall_ticks(_cfg_from({"VESSEL_GOAL_DEBRIEF_STALL_TICKS": 1})) == 2
    )
    assert (
        vgd.resolve_stall_ticks(_cfg_from({"VESSEL_GOAL_DEBRIEF_STALL_TICKS": 500}))
        == 100
    )


# --- goal_signature ---------------------------------------------------------


def test_goal_signature_none_for_no_goal() -> None:
    assert vgd.goal_signature(None) is None
    assert vgd.goal_signature({}) is None
    assert vgd.goal_signature({"description": "x"}) is None


def test_goal_signature_combines_progress_fields() -> None:
    goal = {"id": 7, "current_step": 2, "updated_at": "2026-01-01T00:00:00"}
    assert vgd.goal_signature(goal) == "7:2:2026-01-01T00:00:00"


def test_goal_signature_changes_on_progress() -> None:
    a = {"id": 7, "current_step": 1, "updated_at": "t1"}
    b = {"id": 7, "current_step": 2, "updated_at": "t2"}
    assert vgd.goal_signature(a) != vgd.goal_signature(b)


# --- update_stall_state -----------------------------------------------------


def test_update_stall_state_no_goal_resets() -> None:
    state: Dict[str, Any] = {"sig": "7:1:t", "count": 3}
    assert vgd.update_stall_state(state, None, 4) is False
    assert state == {"sig": None, "count": 0}


def test_update_stall_state_progress_resets_counter() -> None:
    state: Dict[str, Any] = {"sig": None, "count": 0}
    g1 = {"id": 1, "current_step": 0, "updated_at": "t1"}
    vgd.update_stall_state(state, g1, 4)
    vgd.update_stall_state(state, g1, 4)
    assert state["count"] == 1
    # Real progress: new signature -> counter back to 0.
    g2 = {"id": 1, "current_step": 1, "updated_at": "t2"}
    assert vgd.update_stall_state(state, g2, 4) is False
    assert state["count"] == 0
    assert state["sig"] == vgd.goal_signature(g2)


def test_update_stall_state_reaches_threshold() -> None:
    state: Dict[str, Any] = {"sig": None, "count": 0}
    goal = {"id": 9, "current_step": 0, "updated_at": "frozen"}
    results = [vgd.update_stall_state(state, goal, 4) for _ in range(6)]
    # First call establishes the signature (count 0); it takes ``stall_ticks``
    # *unchanged* follow-up ticks to reach the threshold.
    assert results == [False, False, False, False, True, True]
