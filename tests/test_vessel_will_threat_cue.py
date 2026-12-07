"""The slow will beat surfaces a recently-handled danger structurally (any world)."""

from __future__ import annotations

from typing import Any

from core.vessel_beat import build_will_prompt
from plugins.rift_vessel.vessel_base import WorldState


def _ws_with_threat(threat: Any) -> WorldState:
    return WorldState(
        environment="minecraft",
        health=20.0,
        position={"x": 0.0, "y": 64.0, "z": 0.0},
        possible_actions=[],
        flags={"connected": True},
        extra={"threat": threat},
    )


def test_will_prompt_surfaces_threat_cue() -> None:
    prompt = build_will_prompt(_ws_with_threat("drowning"), "minecraft")
    assert "Heads up" in prompt
    assert "air" in prompt.lower()


def test_will_prompt_no_cue_when_safe() -> None:
    prompt = build_will_prompt(_ws_with_threat(None), "minecraft")
    # The survival cue is absent when there is no recent threat.
    assert "instincts already reacted" not in prompt


def test_will_prompt_unknown_threat_still_noted() -> None:
    prompt = build_will_prompt(_ws_with_threat("meteor"), "minecraft")
    assert "instincts already reacted" in prompt
    assert "meteor" in prompt
