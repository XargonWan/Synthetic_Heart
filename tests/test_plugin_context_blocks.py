"""Pin the plugin-supplied prompt blocks and the silent-drop detector.

A plugin's ``get_static_injection()`` output lands in ``context_section`` and is
only visible to the model if a renderer consumes it, so this file pins: the
blocks render on the chat and beat routes, a block supersedes the built-in
provider whose key it replaces, and an injected key nobody renders is named
instead of dropped silently.

The standing scene note (``SCENE_NOTE``) is pinned here too: it is the one block
that does not come from a plugin, so it has to be merged by the core and still
render through the same table, on the same routes, as the ambient blocks.
"""

from pathlib import Path

import pytest

from core.action_parser import _add_core_injections, _add_retraction_injections
from core.prompt_engine import (
    _PLUGIN_CONTEXT_BLOCKS,
    _apply_plugin_block_supersedes,
    _build_context_summary,
    _unrendered_injection_keys,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_PROMPT_ENGINE_SOURCE = (_REPO_ROOT / "core" / "prompt_engine.py").read_text(
    encoding="utf-8"
)


def test_home_block_renders_on_chat_and_beat_routes():
    house = "living room 21.4 C, 3 lights on, nobody home"
    for is_grillo_internal in (False, True):
        summary = _build_context_summary(
            {"home": house, "date": "2026-09-21"},
            is_grillo_internal=is_grillo_internal,
        )
        assert "[Home]" in summary, f"missing heading (grillo={is_grillo_internal})"
        assert house in summary, f"missing house text (grillo={is_grillo_internal})"


def test_weather_and_location_blocks_render():
    summary = _build_context_summary(
        {"home_weather": "cloudy, 25.5°C", "home_location": "Home at 45.4723, 13.6732"}
    )
    assert "[Weather]\ncloudy, 25.5°C" in summary
    assert "[House]\nHome at 45.4723, 13.6732" in summary


def test_blank_or_missing_blocks_add_nothing():
    assert "[Home]" not in _build_context_summary({"home": "   "})
    assert "[Home]" not in _build_context_summary({"home": None})
    assert "[Weather]" not in _build_context_summary({"home_weather": ""})
    assert "[Home]" not in _build_context_summary({})


def test_plugin_block_supersedes_the_legacy_provider_key():
    section = {
        "home_weather": "cloudy, 25.5°C",
        "home_location": "Home at 45.4723, 13.6732",
        "weather": "wttr.in text for the wrong town",
        "location": "Ljubljana",
    }
    dropped = _apply_plugin_block_supersedes(section, section.keys())
    assert sorted(dropped) == ["location", "weather"]
    assert "weather" not in section and "location" not in section
    assert section["home_weather"] and section["home_location"]


def test_without_the_plugin_blocks_the_legacy_keys_are_untouched():
    section = {"weather": "wttr.in text", "location": "Ljubljana", "home": "kitchen on"}
    assert _apply_plugin_block_supersedes(section, section.keys()) == []
    assert section == {
        "weather": "wttr.in text",
        "location": "Ljubljana",
        "home": "kitchen on",
    }
    # A blank block must not supersede anything either.
    blank = {"home_weather": "   ", "weather": "wttr.in text"}
    assert _apply_plugin_block_supersedes(blank, blank.keys()) == []
    assert blank["weather"] == "wttr.in text"


def test_every_declared_plugin_block_is_considered_rendered():
    # The detector must never flag a key the renderer knows about.
    keys = [key for key, _heading, _legacy in _PLUGIN_CONTEXT_BLOCKS]
    assert _unrendered_injection_keys(keys) == []


def test_drop_detector_names_keys_with_no_renderer():
    unrendered = _unrendered_injection_keys(
        {
            "home",
            "persona",
            "weather",
            "upcoming_events",
            "some_plugin_key_nobody_renders",
        }
    )
    assert unrendered == ["some_plugin_key_nobody_renders"]
    assert _unrendered_injection_keys({"home", "memories", "location"}) == []
    assert _unrendered_injection_keys(None) == []


def test_dream_block_renders_on_chat_and_beat_routes():
    # grillo_dream builds this block every turn from 05:00 until
    # GRILLO_DREAM_INJECT_UNTIL; before the table carried it, the model never
    # saw her dream.
    dream = "There was a door in the sea and it opened inward."
    for is_grillo_internal in (False, True):
        summary = _build_context_summary(
            {"todays_dream": dream, "date": "2026-09-26"},
            is_grillo_internal=is_grillo_internal,
        )
        assert "[Today's dream]" in summary, (
            f"missing heading (grillo={is_grillo_internal})"
        )
        assert dream in summary, f"missing dream text (grillo={is_grillo_internal})"


def test_facial_expression_guidance_renders_on_chat_and_beat_routes():
    # The tag protocol the avatar's face depends on; unrendered, the model could
    # never emit [em_NAME:intensity] and the face stayed on whatever
    # emotion_manager set.
    guidance = (
        "You can embed facial expression tags in your message text: [em_NAME:INTENSITY]"
    )
    for is_grillo_internal in (False, True):
        summary = _build_context_summary(
            {"facial_expression_guidance": guidance},
            is_grillo_internal=is_grillo_internal,
        )
        assert "[Facial expressions]" in summary
        assert guidance in summary


def test_dream_and_facial_blocks_are_declared_and_considered_rendered():
    keys = [key for key, _heading, _legacy in _PLUGIN_CONTEXT_BLOCKS]
    assert "todays_dream" in keys
    assert "facial_expression_guidance" in keys
    assert "upcoming_events" in keys
    assert (
        _unrendered_injection_keys({"todays_dream", "facial_expression_guidance"}) == []
    )
    assert _unrendered_injection_keys({"upcoming_events"}) == []


def test_upcoming_events_block_renders_on_chat_and_beat_routes():
    # The event plugin writes this block "informational only, do not act unless
    # relevant" - it is addressed to the model.
    block = (
        "upcoming events (next 3 days) (informational only, do not act unless relevant):\n"
        "- 2026-09-27 10:00 - dentist appointment"
    )
    for is_grillo_internal in (False, True):
        summary = _build_context_summary(
            {"upcoming_events": block, "date": "2026-09-26"},
            is_grillo_internal=is_grillo_internal,
        )
        assert "[Upcoming events]" in summary
        assert "dentist appointment" in summary


def test_every_injected_plugin_block_is_now_rendered():
    # The detector's live warning named exactly three keys; all three are declared.
    assert (
        _unrendered_injection_keys(
            {"todays_dream", "facial_expression_guidance", "upcoming_events"}
        )
        == []
    )


def test_blank_or_missing_dream_and_facial_blocks_add_nothing():
    assert "[Today's dream]" not in _build_context_summary({"todays_dream": "   "})
    assert "[Today's dream]" not in _build_context_summary({})
    assert "[Facial expressions]" not in _build_context_summary(
        {"facial_expression_guidance": None}
    )


def test_both_renderers_use_the_same_block_table():
    # Chat/beat summary plus the live route: a key rendered by only one of them
    # is the exact shape of the bug this file exists to prevent.
    # (both also draw the blocks extensions registered, see core.context_blocks)
    import re

    loops = re.findall(
        r"for _plugin_key, _plugin_heading, _plugin_legacy in \(\s*"
        r"\*_PLUGIN_CONTEXT_BLOCKS,\s*\*_extension_blocks\(\),?\s*\):",
        _PROMPT_ENGINE_SOURCE,
    )
    assert len(loops) >= 2


def test_setting_block_renders_on_chat_and_beat_routes():
    scene = "Scar and Dee are in the same room, speaking out loud"
    for is_grillo_internal in (False, True):
        summary = _build_context_summary(
            {"scene": scene, "date": "2026-09-22"},
            is_grillo_internal=is_grillo_internal,
        )
        assert "[Setting]" in summary, f"missing heading (grillo={is_grillo_internal})"
        assert scene in summary, f"missing scene text (grillo={is_grillo_internal})"


def test_setting_block_leads_the_ambient_blocks():
    summary = _build_context_summary(
        {"scene": "same room", "home": "kitchen on", "home_weather": "cloudy"}
    )
    assert summary.index("[Setting]") < summary.index("[Home]")
    assert summary.index("[Home]") < summary.index("[Weather]")


def test_blank_or_missing_setting_block_adds_nothing():
    assert "[Setting]" not in _build_context_summary({"scene": "   "})
    assert "[Setting]" not in _build_context_summary({"scene": None})
    assert "[Setting]" not in _build_context_summary({})


def test_setting_block_is_declared_and_considered_rendered():
    # The drop detector must accept the core-sourced key, so a deployment that
    # sets SCENE_NOTE never sees it reported as an unrendered injection.
    assert "scene" in [key for key, _heading, _legacy in _PLUGIN_CONTEXT_BLOCKS]
    assert _unrendered_injection_keys(["scene"]) == []


def test_core_injections_carry_the_scene_note(monkeypatch):
    monkeypatch.setattr(
        "core.config_manager.config_registry.get_value",
        lambda k, d, **kwargs: (
            "same room, speaking not typing" if k == "SCENE_NOTE" else d
        ),
    )
    injections = _add_core_injections({})
    assert injections["scene"] == "same room, speaking not typing"


def test_core_injections_skip_a_blank_scene_note(monkeypatch):
    monkeypatch.setattr(
        "core.config_manager.config_registry.get_value",
        lambda k, d, **kwargs: "   ",
    )
    assert "scene" not in _add_core_injections({})


def test_core_injections_keep_the_other_keys_and_never_raise(monkeypatch):
    def _boom(*args, **kwargs):
        raise RuntimeError("config unavailable")

    monkeypatch.setattr("core.config_manager.config_registry.get_value", _boom)
    result = _add_core_injections({"home": "kitchen on"})
    assert result["home"] == "kitchen on" and "scene" not in result
    # Karada's own block does not depend on the config store.
    assert "facial_expression_guidance" in result


def test_retraction_blocks_render_and_are_considered_rendered():
    summary = _build_context_summary(
        {
            "known_false_claims": "- the trip does not exist",
            "pending_retractions": "- [rtr-1] someone says X is false",
        }
    )
    assert "[Known false claims]\n- the trip does not exist" in summary
    assert "[Retractions awaiting the trainer]" in summary
    assert (
        _unrendered_injection_keys(["known_false_claims", "pending_retractions"]) == []
    )


def test_blank_retraction_blocks_add_nothing():
    summary = _build_context_summary({"known_false_claims": "  "})
    assert "[Known false claims]" not in summary


@pytest.mark.asyncio
async def test_retraction_injections_carry_active_and_pending_claims():
    from core.soul.models import RetractedClaim
    from core.soul.repository import InMemorySoulRepository

    repo = InMemorySoulRepository()
    await repo.upsert_retracted_claim(
        RetractedClaim(
            id="", subject="Ca Senz Autobus", claim="the trip", status="active"
        )
    )
    await repo.upsert_retracted_claim(
        RetractedClaim(id="", subject="Other thing", claim="other", status="pending")
    )

    class _Soul:
        def get_repository(self):
            return repo

    from core import core_initializer

    original = dict(core_initializer.PLUGIN_REGISTRY)
    core_initializer.PLUGIN_REGISTRY["soul_plugin"] = _Soul()
    try:
        injections = await _add_retraction_injections({"home": "kitchen on"})
    finally:
        core_initializer.PLUGIN_REGISTRY.clear()
        core_initializer.PLUGIN_REGISTRY.update(original)
    assert injections["home"] == "kitchen on"
    assert "the trip" in injections["known_false_claims"]
    assert "other" in injections["pending_retractions"]


@pytest.mark.asyncio
async def test_retraction_injections_never_raise_without_soul():
    assert await _add_retraction_injections({"home": "x"}) == {"home": "x"}


def test_a_block_an_extension_registered_renders_on_the_chat_and_beat_routes():
    from core import context_blocks

    context_blocks.register("ext_dev_weather_now", "[Forecast]")
    try:
        for is_grillo_internal in (False, True):
            summary = _build_context_summary(
                {"ext_dev_weather_now": "rain until noon", "date": "2026-09-21"},
                is_grillo_internal=is_grillo_internal,
            )
            assert "[Forecast]\nrain until noon" in summary
        assert _unrendered_injection_keys(["ext_dev_weather_now"]) == []
    finally:
        context_blocks.unregister("ext_dev_weather_now")
    # once the extension is gone its key is an unrendered one again, and is not drawn
    assert _unrendered_injection_keys(["ext_dev_weather_now"]) == [
        "ext_dev_weather_now"
    ]
    assert "[Forecast]" not in _build_context_summary({"ext_dev_weather_now": "rain"})
