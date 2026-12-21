"""The Rift Vessel's world-agnostic defaults around the starter-goal progression.

What a world derives its progression context from (Minecraft's inventory and blocks) is its
adapter's and is tested with it; these are the base-class default and the telemetry
classification every world shares.
"""

from __future__ import annotations

from plugins.rift_vessel.vessel_base import VesselConnectorBase


def test_base_progression_context_default_is_none() -> None:
    class _Bare(VesselConnectorBase):
        async def connect(self, settings, on_event):  # type: ignore[override]
            return True

        async def disconnect(self):  # type: ignore[override]
            return None

        async def get_world_state(self):  # type: ignore[override]
            return None

        async def act(self, action, payload):  # type: ignore[override]
            from plugins.rift_vessel.vessel_base import VesselActionResult

            return VesselActionResult(ok=True)

    assert _Bare().get_progression_context() is None


# ----------------------------------------------------------------------
# is_ephemeral_event — pure-log telemetry vs durable game-experience
# ----------------------------------------------------------------------


def test_ephemeral_event_types_are_pure_log() -> None:
    from plugins.rift_vessel.vessel_base import (
        EPHEMERAL_EVENT_TYPES,
        is_ephemeral_event,
    )

    # Every declared telemetry kind classifies as ephemeral (pure log).
    for kind in ("sighting", "gather", "proximity", "spawn", "movement", "status"):
        assert kind in EPHEMERAL_EVENT_TYPES
        assert is_ephemeral_event(kind) is True


def test_durable_event_types_are_persisted() -> None:
    from plugins.rift_vessel.vessel_base import is_ephemeral_event

    # Game-experience kinds worth remembering are NOT ephemeral.
    for kind in ("chat", "damage", "death", "self_monologue", "disconnect"):
        assert is_ephemeral_event(kind) is False


def test_unknown_event_defaults_to_durable() -> None:
    from plugins.rift_vessel.vessel_base import is_ephemeral_event

    # Safe default: a new/unknown event kind is never silently dropped.
    assert is_ephemeral_event("some_new_event_kind") is False
    assert is_ephemeral_event("") is False
    assert is_ephemeral_event(None) is False
