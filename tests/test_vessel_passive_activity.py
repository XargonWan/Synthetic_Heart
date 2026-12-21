"""Passive activity: the Vessel's lowest embodiment layer, valid for every world.

The Vessel (not a world) owns *when* the body is offered to passive activity and for how long
(the lease); the connector owns *what* a step is. No world, verb or item is named here.
"""

from __future__ import annotations

from typing import Any

import pytest

from core import vessel_beat
from interface.vessel_interface import VesselInterface
from plugins.rift_vessel.vessel_base import MOTOR_IDLE_REASONS, VesselConnectorBase


def _cfg(**values: Any):
    return lambda key, default=None: values.get(key, default)


class _Body:
    """A duck-typed connector that records what it was asked."""

    def __init__(self, answer: dict[str, Any] | None = None) -> None:
        self.leases: list[dict[str, Any]] = []
        self._answer = (
            answer
            if answer is not None
            else {
                "acted": True,
                "action": "stroll",
                "reason": "passive_activity",
            }
        )

    async def passive_step(self, lease: dict[str, Any]) -> dict[str, Any]:
        self.leases.append(dict(lease))
        return dict(self._answer)


def _interface() -> VesselInterface:
    return VesselInterface.__new__(VesselInterface)


def _ready(interface: VesselInterface) -> VesselInterface:
    interface._passive_ticks = {}
    return interface


IDLE = {"acted": False, "reason": "no_goal"}


# ------------------------------------------------------------------ pure helpers


def test_the_lease_counts_steps_and_expires_at_the_limit() -> None:
    assert vessel_beat.passive_lease(0, 3) == {
        "tick": 0,
        "max_ticks": 3,
        "expired": False,
    }
    assert vessel_beat.passive_lease(2, 3)["expired"] is False
    assert vessel_beat.passive_lease(3, 3)["expired"] is True


def test_the_lease_is_fail_safe_on_junk() -> None:
    lease = vessel_beat.passive_lease(-5, 0)
    assert lease == {"tick": 0, "max_ticks": 1, "expired": False}


def test_lease_ticks_are_clamped_and_fail_safe() -> None:
    assert vessel_beat.resolve_passive_lease_ticks(_cfg()) == 12
    assert (
        vessel_beat.resolve_passive_lease_ticks(
            _cfg(VESSEL_PASSIVE_ACTIVITY_LEASE_TICKS=1)
        )
        == 2
    )
    assert (
        vessel_beat.resolve_passive_lease_ticks(
            _cfg(VESSEL_PASSIVE_ACTIVITY_LEASE_TICKS=9999)
        )
        == 200
    )
    assert (
        vessel_beat.resolve_passive_lease_ticks(
            _cfg(VESSEL_PASSIVE_ACTIVITY_LEASE_TICKS="junk")
        )
        == 12
    )


def test_the_layer_is_on_by_default_and_off_when_the_config_fails() -> None:
    assert vessel_beat.is_passive_activity_enabled(_cfg()) is True
    assert (
        vessel_beat.is_passive_activity_enabled(
            _cfg(VESSEL_PASSIVE_ACTIVITY_ENABLED=False)
        )
        is False
    )

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("config down")

    assert vessel_beat.is_passive_activity_enabled(boom) is False


# --------------------------------------------------------- the connector contract


@pytest.mark.asyncio
async def test_a_connector_without_passive_activity_is_unchanged() -> None:
    """The default hook is a plain no-op and is not abstract, so no world is forced to have it."""
    assert await VesselConnectorBase.passive_step(object(), {}) == {  # type: ignore[arg-type]
        "acted": False,
        "reason": "no_passive_activity",
    }
    assert "passive_step" not in VesselConnectorBase.__abstractmethods__


def test_the_idle_reasons_are_the_signal_that_the_body_is_free() -> None:
    assert "no_goal" in MOTOR_IDLE_REASONS
    assert "deliberate_action_in_flight" not in MOTOR_IDLE_REASONS
    assert "not_connected" not in MOTOR_IDLE_REASONS


# ----------------------------------------------------------- the scheduler's offer


@pytest.mark.asyncio
async def test_a_free_body_is_offered_to_passive_activity() -> None:
    interface, body = _ready(_interface()), _Body()
    result = await interface._maybe_run_passive_step(
        body, "any", IDLE, player_active=False, cfg=_cfg()
    )
    assert result and result["acted"] is True
    assert body.leases == [{"tick": 0, "max_ticks": 12, "expired": False}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "motor",
    [
        {"acted": True, "action": "goto"},
        {"acted": False, "reason": "deliberate_action_in_flight"},
        {"acted": False, "reason": "not_connected"},
        {"acted": False, "reason": "no_motorics"},
        "junk",
        None,
    ],
)
async def test_a_body_the_motor_tick_has_taken_is_never_offered(motor: Any) -> None:
    interface, body = _ready(_interface()), _Body()
    interface._passive_ticks["any"] = 5
    assert (
        await interface._maybe_run_passive_step(
            body, "any", motor, player_active=False, cfg=_cfg()
        )
        is None
    )
    assert body.leases == []
    assert "any" not in interface._passive_ticks  # a busy body ends the lease


@pytest.mark.asyncio
async def test_a_person_talking_to_her_pre_empts_it() -> None:
    interface, body = _ready(_interface()), _Body()
    await interface._maybe_run_passive_step(
        body, "any", IDLE, player_active=True, cfg=_cfg()
    )
    assert body.leases == []


@pytest.mark.asyncio
async def test_the_switch_turns_it_off() -> None:
    interface, body = _ready(_interface()), _Body()
    await interface._maybe_run_passive_step(
        body,
        "any",
        IDLE,
        player_active=False,
        cfg=_cfg(VESSEL_PASSIVE_ACTIVITY_ENABLED=False),
    )
    assert body.leases == []


@pytest.mark.asyncio
async def test_a_connector_with_no_such_hook_is_skipped() -> None:
    interface = _ready(_interface())
    assert (
        await interface._maybe_run_passive_step(
            object(), "any", IDLE, player_active=False, cfg=_cfg()
        )
        is None
    )


@pytest.mark.asyncio
async def test_the_lease_grows_expires_and_restarts() -> None:
    interface, body = _ready(_interface()), _Body()
    cfg = _cfg(VESSEL_PASSIVE_ACTIVITY_LEASE_TICKS=3)
    for _ in range(5):
        await interface._maybe_run_passive_step(
            body, "any", IDLE, player_active=False, cfg=cfg
        )
    assert [(c["tick"], c["expired"]) for c in body.leases] == [
        (0, False),
        (1, False),
        (2, False),
        (3, True),  # the connector is told to let its selection go ...
        (0, False),  # ... and the next step is a fresh lease
    ]


@pytest.mark.asyncio
async def test_each_world_has_its_own_lease() -> None:
    interface, body = _ready(_interface()), _Body()
    for world in ("a", "a", "b"):
        await interface._maybe_run_passive_step(
            body, world, IDLE, player_active=False, cfg=_cfg()
        )
    assert [c["tick"] for c in body.leases] == [0, 1, 0]


@pytest.mark.asyncio
async def test_a_connector_that_did_nothing_or_failed_ends_the_lease_quietly() -> None:
    interface = _ready(_interface())
    interface._passive_ticks["any"] = 4
    idle = _Body({"acted": False, "reason": "nothing_to_do"})
    await interface._maybe_run_passive_step(
        idle, "any", IDLE, player_active=False, cfg=_cfg()
    )
    assert "any" not in interface._passive_ticks

    class Broken:
        async def passive_step(self, lease: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("bridge down")

    interface._passive_ticks["any"] = 4
    assert (
        await interface._maybe_run_passive_step(
            Broken(), "any", IDLE, player_active=False, cfg=_cfg()
        )
        is None
    )
    assert "any" not in interface._passive_ticks


@pytest.mark.asyncio
async def test_the_motor_tick_offers_the_free_body_after_its_own_step(
    monkeypatch,
) -> None:
    """End to end through the scheduler hook: motor_step first, then the offer, in that order."""
    import interface.vessel_interface as vi

    calls: list[str] = []

    class Body(_Body):
        async def motor_step(self, goal: Any) -> dict[str, Any]:
            calls.append("motor")
            return dict(IDLE)

        async def passive_step(self, lease: dict[str, Any]) -> dict[str, Any]:
            calls.append("passive")
            return await super().passive_step(lease)

    body = Body()
    interface = _ready(_interface())
    interface._last_motor_tick_at = 0.0
    interface._last_player_activity_at = -1e9

    class Manager:
        def has_active_session(self) -> bool:
            return True

    async def connector() -> Any:
        return body

    async def world_state() -> tuple[str, Any]:
        return "any", None

    async def sightings(*_a: Any, **_k: Any) -> None:
        calls.append("sightings")

    monkeypatch.setattr(vi, "get_vessel_session_manager", lambda: Manager())
    monkeypatch.setattr(
        vi.config_registry, "get_value", lambda key, default=None, **_k: default
    )
    monkeypatch.setattr(interface, "_active_connector", connector)
    monkeypatch.setattr(interface, "_read_active_world_state", world_state)
    monkeypatch.setattr(interface, "_collect_en_route_sightings", sightings)
    monkeypatch.setattr(vessel_beat, "is_autonomy_enabled", lambda _cfg: True)

    await interface._maybe_run_motor_tick()

    assert calls[:2] == ["motor", "passive"]
    assert body.leases == [{"tick": 0, "max_ticks": 12, "expired": False}]
