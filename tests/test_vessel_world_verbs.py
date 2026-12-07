"""What the model is offered of a world's verbs: the Core set a world opts in to, and the world's own.

The worlds here are stubs; what RetroXR itself offers is tested with the RetroXR extension (plugins repository).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

SCHEMA = {
    "description": "x",
    "required_fields": [],
    "optional_fields": [],
    "security_level": "low",
}


def _plugin_in(monkeypatch: pytest.MonkeyPatch, world: str, connector: Any):
    """A VesselPlugin embodied in ``world``, whose connector is ``connector``."""
    from plugins.rift_vessel.vessel_plugin import VesselPlugin

    monkeypatch.setattr(VesselPlugin, "refresh_config", lambda self: None)
    monkeypatch.setattr(
        "plugins.rift_vessel.vessel_plugin.register_plugin", lambda name, inst: None
    )
    plugin = VesselPlugin()
    monkeypatch.setattr(
        "plugins.rift_vessel.vessel_plugin.VESSEL_REGISTRY.load_connector",
        lambda name: connector,
    )
    monkeypatch.setattr(VesselPlugin, "_connected_world", lambda self: world)
    return plugin


def _offered(plugin: Any, world: str) -> dict[str, dict[str, Any]]:
    prefix = f"vessel_{world}_"
    return {
        n.removeprefix(prefix): a
        for n, a in plugin.get_supported_actions().items()
        if n.startswith(prefix)
    }


def _world(
    core_verbs: Any,
    extras: dict[str, Any] | None = None,
    descriptions: dict[str, str] | None = None,
) -> Any:
    return SimpleNamespace(
        core_verbs=core_verbs,
        get_world_actions=lambda: dict(extras or {}),
        core_verb_descriptions=dict(descriptions or {}),
    )


def test_combine_is_offered_when_the_world_opts_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _world(
        frozenset({"say", "combine", "follow", "unfollow"}),
        {verb: dict(SCHEMA) for verb in ("hand_over", "put_down", "operate")},
    )
    offered = _offered(_plugin_in(monkeypatch, "room", world), "room")
    assert {"combine", "hand_over", "put_down", "follow", "unfollow", "operate"} <= set(
        offered
    )
    combine = offered["combine"]
    assert combine["required_fields"] == ["target"] and combine["optional_fields"] == [
        "item",
        "how",
    ]


def test_combine_is_not_offered_when_the_world_does_not_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered = _offered(
        _plugin_in(
            monkeypatch,
            "room",
            _world(frozenset({"say", "follow"}), {"hand_over": dict(SCHEMA)}),
        ),
        "room",
    )
    assert "combine" not in offered and "hand_over" in offered


def test_a_world_that_never_heard_of_combine_is_not_offered_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A world that restricts nothing (core_verbs None, Minecraft's case) still gets the historic set, without the new verb."""
    offered = _offered(_plugin_in(monkeypatch, "minecraft", _world(None)), "minecraft")
    assert "use" in offered and "attack" in offered, (
        "the historic core set is still there"
    )
    assert "combine" not in offered


def test_a_world_can_opt_in_to_only_some_core_verbs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered = _offered(
        _plugin_in(monkeypatch, "somegame", _world(frozenset({"say", "combine"}))),
        "somegame",
    )
    assert set(offered) >= {"say", "combine"} and "use" not in offered


def test_a_world_can_describe_a_core_verb_in_its_own_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The generic text promises a target and 'fails if there is nothing to follow'; in a room it is always the player."""
    world = _world(
        frozenset({"say", "follow", "unfollow"}),
        descriptions={
            "follow": "Follow the player around the {world} room. No target is needed."
        },
    )
    offered = _offered(_plugin_in(monkeypatch, "retroxr", world), "retroxr")
    assert "No target is needed" in offered["follow"]["description"]
    assert "retroxr room" in offered["follow"]["description"], "the world is filled in"
    assert "Fails if there is nothing" not in offered["follow"]["description"]


def test_other_worlds_still_offer_every_core_verb() -> None:
    """core_verbs is opt-in: a world that does not say gets the historic full set."""
    from plugins.rift_vessel.vessel_base import VesselConnectorBase
    from plugins.rift_vessel.vessel_plugin import VesselPlugin

    assert VesselConnectorBase.core_verbs is None
    assert (
        VesselPlugin._core_verbs_for("") is None
        and VesselPlugin._core_verbs_for("vessel") is None
    )
