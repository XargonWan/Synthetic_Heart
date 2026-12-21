"""What a world is told about her body: the skin's model, the animations by name, her name.

(The RetroXR extension lives in the plugins repository; this is the Core's half of its handshake.)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from plugins.rift_vessel import embodiment_assets


def _skin(root: Path, name: str, clips: dict[str, list[str]]) -> None:
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "model.vrm").write_bytes(b"vrm")
    for folder, files in clips.items():
        d = root / name / "animations" / folder
        d.mkdir(parents=True, exist_ok=True)
        for f in files:
            (d / f).write_bytes(b"fbx")


async def test_animation_lookup_order(tmp_path: Path) -> None:
    _skin(tmp_path, "Rei", {"greet": ["Wave.fbx"], "vessel/walk": ["WalkRei.fbx"]})
    _skin(
        tmp_path, "Mine", {"vessel/walk": ["WalkMine.fbx"], "vessel/sit": ["Sit.fbx"]}
    )

    # the skin's own vessel clip beats the fallback skin's
    assert (
        embodiment_assets.resolve_animation("walk", "Mine", tmp_path)["clips"][0][
            "file"
        ]
        == "WalkMine.fbx"
    )
    # a state folder is found when there is no vessel clip
    got = embodiment_assets.resolve_animation("greet", "Mine", tmp_path)
    assert got["skin"] == "Rei" and got["namespace"] == "state"
    # nothing anywhere
    assert embodiment_assets.resolve_animation("moonwalk", "Mine", tmp_path) is None


async def test_turns_filed_under_walk_are_animations_of_their_own(
    tmp_path: Path,
) -> None:
    # Rei's walk/ keeps Walking.fbx in walk/walk/ and the turns beside it: asking for walk must not hand over the turns.
    _skin(
        tmp_path,
        "Rei",
        {
            "walk/walk": ["Walking.fbx"],
            "walk/turn_left": ["Left Turn.fbx"],
            "walk/turn_right": ["Right Turn.fbx"],
        },
    )
    walk = embodiment_assets.resolve_animation("walk", "Rei", tmp_path)
    assert walk is not None and [c["file"] for c in walk["clips"]] == ["Walking.fbx"]
    left = embodiment_assets.resolve_animation("turn_left", "Rei", tmp_path)
    assert (
        left is not None
        and left["namespace"] == "nested"
        and [c["file"] for c in left["clips"]] == ["Left Turn.fbx"]
    )
    assert [
        c["file"]
        for c in embodiment_assets.resolve_animation("turn_right", "Rei", tmp_path)[
            "clips"
        ]
    ] == ["Right Turn.fbx"]
    # a skin with a flat walk/ (Zero) is unchanged, and a variant folder is still a variant
    _skin(
        tmp_path,
        "Zero",
        {"walk": ["Walking.fbx"], "idle/happy": ["Happy.fbx"], "idle": ["Idle.fbx"]},
    )
    assert [
        c["file"]
        for c in embodiment_assets.resolve_animation("walk", "Zero", tmp_path)["clips"]
    ] == ["Walking.fbx"]
    assert sorted(
        c["file"]
        for c in embodiment_assets.resolve_animation("idle", "Zero", tmp_path)["clips"]
    ) == ["Happy.fbx", "Idle.fbx"]


async def test_the_skins_folder_is_the_repositorys(tmp_path: Path) -> None:
    # It was `parent.parent` of core/ once, and moving the module under plugins/ silently pointed it at plugins/skins.
    assert embodiment_assets.SKINS_ROOT.name == "skins"
    assert (embodiment_assets.SKINS_ROOT.parent / "plugins" / "rift_vessel").is_dir(), (
        "its parent is the repository root"
    )


async def test_a_loose_clip_with_the_word_in_its_name_is_found_last(
    tmp_path: Path,
) -> None:
    # Rei's skin ships "Texting And Walking.fbx" at the top of animations/, with no folder of its own.
    base = tmp_path / "Rei" / "animations"
    base.mkdir(parents=True)
    (base / "Texting And Walking.fbx").write_bytes(b"x")
    (base / "Thankful.fbx").write_bytes(b"x")
    got = embodiment_assets.resolve_animation("walk", "Rei", tmp_path)
    assert (
        got is not None
        and got["namespace"] == "loose"
        and got["clips"][0]["file"] == "Texting And Walking.fbx"
    )
    assert (
        embodiment_assets.resolve_animation("thank", "Rei", tmp_path)["clips"][0][
            "file"
        ]
        == "Thankful.fbx"
    )
    assert embodiment_assets.resolve_animation("moon", "Rei", tmp_path) is None, (
        "a word must START with the name"
    )
    assert embodiment_assets.resolve_animation("ing", "Rei", tmp_path) is None, (
        "not a piece from the middle of one"
    )
    # a folder or a vessel clip still wins over a loose file
    (base / "vessel" / "walk").mkdir(parents=True)
    (base / "vessel" / "walk" / "Proper.fbx").write_bytes(b"x")
    assert (
        embodiment_assets.resolve_animation("walk", "Rei", tmp_path)["clips"][0]["file"]
        == "Proper.fbx"
    )


async def test_animation_names_cannot_climb_out_of_the_skins(tmp_path: Path) -> None:
    _skin(tmp_path, "Rei", {"idle": ["Idle.fbx"]})
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "x.fbx").write_bytes(b"x")
    for bad in ("..", "../secret", "a/b", "..\\secret", ""):
        assert embodiment_assets.resolve_animation(bad, "Rei", tmp_path) is None, bad
    assert embodiment_assets.resolve_animation("idle", "../Rei", tmp_path) is None


async def test_descriptor_travels_with_the_clip(tmp_path: Path) -> None:
    _skin(tmp_path, "Rei", {"vessel/sit": ["Sit.fbx"]})
    desc = {"fps": 30, "loop": {"start_frame": 1, "end_frame": 9}}
    (tmp_path / "Rei" / "animations" / "vessel" / "sit" / "Sit.fbx.json").write_text(
        json.dumps(desc)
    )
    clip = embodiment_assets.resolve_animation("sit", "Rei", tmp_path)["clips"][0]
    assert clip["url"] == "/skins/Rei/animations/vessel/sit/Sit.fbx"
    assert clip["descriptor"] == desc
    assert clip["descriptor_url"].endswith("Sit.fbx.json")


async def test_describe_assets_names_missing_animations(tmp_path: Path) -> None:
    _skin(tmp_path, "Rei", {"vessel/walk": ["Walk.fbx"]})
    body = await embodiment_assets.describe_assets(
        ["walk", "dance"], skins_root=tmp_path
    )
    assert body["skin"] == "Rei"
    assert body["model"]["url"] == "/skins/Rei/model.vrm"
    assert list(body["animations"]) == ["walk"]
    assert body["missing_animations"] == ["dance"]
    assert body["manifest_url"] == "/api/karada/assets/manifest"
    assert body["persona"] == {}, "no persona.json in the skin: nothing is promised"


async def test_describe_assets_points_at_the_skins_persona_not_the_models_folder(
    tmp_path: Path,
) -> None:
    """The model may come from /avatars/ (the server's active VRM): its face map is still the SKIN's persona.json."""
    _skin(tmp_path, "Rei", {"vessel/walk": ["Walk.fbx"]})
    (tmp_path / "Rei" / "persona.json").write_text(
        '{"blendshape_map": {"mouth_smile": "happy"}}', encoding="utf-8"
    )
    body = await embodiment_assets.describe_assets(["walk"], skins_root=tmp_path)
    assert body["persona"] == {"url": "/skins/Rei/persona.json"}


def test_no_rift_vessel_plugin_file_names_the_queue_internals() -> None:
    """core_initializer SKIPS a plugin file (tests in the plugin folder too) that mentions the message queue's
    internals: the whole connector, silently, and the Summoner then sits on LINKING for ever. The tokens are built
    here so that this file does not trip the same rule."""
    root = Path(embodiment_assets.__file__).resolve().parent
    forbidden = ("message_queue." + "_queue", "_queue." + "put(", "_queue." + "_queue")
    offenders = [
        f"{p.relative_to(root)}: {tok}"
        for p in root.rglob("*.py")
        if "__pycache__" not in p.parts
        for tok in forbidden
        if tok in p.read_text(encoding="utf-8")
    ]
    assert offenders == [], f"the plugin loader would refuse these files: {offenders}"


@pytest.mark.asyncio
async def test_her_body_carries_the_current_persona_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The mod labels the chat with it instead of a fixed word."""
    import core.persona_manager as pm
    from core.extensions.vessels import CoreVesselHost

    class _Persona:
        name = "Rei"

    class _Manager:
        def get_current_persona(self):
            return _Persona()

    monkeypatch.setattr(pm, "get_persona_manager", lambda: _Manager())
    body = await CoreVesselHost().describe_body([])
    assert body["name"] == "Rei"


@pytest.mark.asyncio
async def test_her_body_has_no_name_without_a_persona(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.persona_manager as pm
    from core.extensions.vessels import CoreVesselHost

    monkeypatch.setattr(pm, "get_persona_manager", lambda: None)
    body = await CoreVesselHost().describe_body([])
    assert "name" not in body, "no persona: the world falls back to its own word"
