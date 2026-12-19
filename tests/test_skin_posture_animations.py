"""The shipped Rei animations for the posture / activity states (sit, crouch, gaming), the think loop,
and the walk a world can ask for (Rei's and Zero's own)."""

import json
from pathlib import Path

import pytest

from core.animation_handler import (
    ANIMATION_STATE_PRIORITIES,
    AnimationState,
    get_karada_state_server,
)
from plugins.rift_vessel.embodiment_assets import SKINS_ROOT, resolve_animation

REI_ANIMS = SKINS_ROOT / "Rei" / "animations"


@pytest.fixture
def handler():
    h = get_karada_state_server()
    h._registered_state_animations.clear()
    h._state_aliases.clear()
    h._search_paths = []
    return h


def _descriptor(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_posture_states_exist_and_give_way_to_talking_and_thinking():
    for name in ("sit", "crouch", "gaming"):
        state = AnimationState(name)
        assert state.value == name
    p = ANIMATION_STATE_PRIORITIES
    assert 0 < p[AnimationState.SIT] < p[AnimationState.WRITE]
    assert 0 < p[AnimationState.CROUCH] < p[AnimationState.WRITE]
    assert p[AnimationState.GAMING] < p[AnimationState.WRITE] < p[AnimationState.TALK] < p[AnimationState.THINK]


def test_sit_rotation_is_the_chair_clip_not_the_bed_one(handler):
    variants = handler.get_animation_variants("sit")
    assert variants["loop"] == ["Sitting Idle.fbx"]
    assert not [v for v in variants["post"] + variants["other"] if "bed" in v.lower()]
    # kept for later, on its own: a bed is a different thing to sit on
    assert (REI_ANIMS / "sit" / "bed" / "sit-bed-swing-legs.fbx").is_file()


def test_crouch_loops_and_stands_up_once(handler):
    variants = handler.get_animation_variants("crouch")
    assert variants["loop"] == ["Crouching Idle.fbx"]
    assert variants["post"] == ["Crouch To Stand.fbx"]


def test_gaming_moves_the_upper_body_only(handler):
    variants = handler.get_animation_variants("gaming")
    assert variants["loop"] == ["Gaming-sitting.fbx"]
    assert _descriptor(REI_ANIMS / "gaming" / "Gaming-sitting.fbx.json")["mask"] == "upper_body"


def test_give_holds_both_arms_out_with_the_upper_body_only(handler):
    """The pose of handing something over (tools/make_give_clip.py): a layer, brought up once, then held and repeated."""
    assert AnimationState("give").value == "give"
    p = ANIMATION_STATE_PRIORITIES
    assert 0 < p[AnimationState.GIVE] < p[AnimationState.WRITE]
    assert "Give.fbx" in handler.get_animation_variants("give")["loop"]
    d = _descriptor(REI_ANIMS / "give" / "Give.fbx.json")
    assert d["mask"] == "upper_body"
    assert d["intro"]["end_frame"] == d["loop"]["start_frame"], "the arms come up, then the pose is held: one run of frames"
    assert d["loop"]["end_frame"] - d["loop"]["start_frame"] >= 30, "a held pose is longer than a second at 30 fps"
    assert "outro" not in d and "play_once" not in d, "a layer loops until it is taken off; it has no way out of its own"


def test_the_manifest_offers_the_new_states(handler):
    states = {e.get("state") for e in handler.get_animation_manifest()["animations"].values()}
    assert {"sit", "crouch", "gaming", "give"} <= states


def test_thinking_has_a_loop_that_closes_on_itself():
    """intro -> loop -> outro are one run of frames, and the loop is made to repeat without a step.

    A held pose DRIFTS (Thinking has no cycle in it), so a plain repeat steps every second. The descriptor asks the
    client to bake a seamless loop (`crossfade_frames`, 2ac2fde0, which replaced the earlier `blend_frames` 54..74
    window): the window's end is crossfaded toward its start over that many frames."""
    d = _descriptor(REI_ANIMS / "think" / "Thinking.fbx.json")
    intro, loop, outro = d["intro"], d["loop"], d["outro"]
    assert intro["start_frame"] == 0
    assert intro["end_frame"] == loop["start_frame"]
    assert loop["end_frame"] == outro["start_frame"]
    assert (loop["start_frame"], loop["end_frame"]) == (49, 70)
    crossfade = loop["crossfade_frames"]
    assert crossfade >= 8, "a plain cut steps by the drift"
    assert crossfade <= loop["end_frame"] - loop["start_frame"], "the crossfade fits inside the window"
    assert "blend_frames" not in loop, "the old blend window is gone; the crossfade replaced it"
    assert outro["end_frame"] <= 127  # the clip has 128 frames


def test_each_skin_walks_with_its_own_clip():
    rei = resolve_animation("walk", "Rei")
    assert rei["namespace"] == "state"
    assert [c["file"] for c in rei["clips"]] == ["Walking.fbx"]
    zero = resolve_animation("walk", "Zero")
    assert zero["skin"] == "Zero", "Zero's own walk, not Rei's"
    assert zero["clips"][0]["url"] == "/skins/Zero/animations/walk/Walking.fbx"
