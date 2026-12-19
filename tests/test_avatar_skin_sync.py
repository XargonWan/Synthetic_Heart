"""The persona knows how its skin looks even when the skin was activated before the state existed."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.webui import SynthWebUIInterface

SKINS = Path(__file__).resolve().parent.parent / "skins"


def _fake(vrm_dir: Path, active: str) -> Any:
    return SimpleNamespace(vrm_dir=vrm_dir, active_vrm=active)


def test_the_active_copy_is_matched_to_its_skin_by_content(tmp_path: Path) -> None:
    shutil.copy2(SKINS / "Zero" / "model.vrm", tmp_path / "model_1a2b3c4d.vrm")
    assert (
        SynthWebUIInterface._skin_of_active_model(_fake(tmp_path, "model_1a2b3c4d.vrm"))
        == "Zero"
    )


def test_a_custom_model_belongs_to_no_skin(tmp_path: Path) -> None:
    (tmp_path / "mine.vrm").write_bytes(b"glTF-not-a-skin" * 50)
    assert (
        SynthWebUIInterface._skin_of_active_model(_fake(tmp_path, "mine.vrm")) is None
    )


def test_no_active_model_belongs_to_no_skin(tmp_path: Path) -> None:
    assert SynthWebUIInterface._skin_of_active_model(_fake(tmp_path, "")) is None
    assert (
        SynthWebUIInterface._skin_of_active_model(_fake(tmp_path, "gone.vrm")) is None
    )


@pytest.mark.asyncio
async def test_an_empty_skin_state_is_filled_from_the_active_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copy2(SKINS / "Zero" / "model.vrm", tmp_path / "model_ffff0000.vrm")
    recorded: list[tuple[str, bool]] = []

    async def record(skin_dir: Path, name: str, *, announce: bool = True) -> None:
        recorded.append((name, announce))

    fake = SimpleNamespace(
        vrm_dir=tmp_path,
        active_vrm="model_ffff0000.vrm",
        _current_skin=None,
        _record_skin_change=record,
    )
    fake._derive_skin_from_active_vrm = lambda: (
        SynthWebUIInterface._derive_skin_from_active_vrm(fake)
    )
    fake._skin_of_active_model = lambda: SynthWebUIInterface._skin_of_active_model(fake)
    monkeypatch.setattr("core.system_events.get_avatar_skin_block", lambda: "")
    await SynthWebUIInterface.sync_avatar_skin_state(fake)
    assert recorded == [("Zero", False)]
    assert fake._current_skin == "Zero"


@pytest.mark.asyncio
async def test_a_known_skin_state_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called: list[str] = []

    async def record(*args: Any, **kwargs: Any) -> None:
        called.append("record")

    fake = SimpleNamespace(_record_skin_change=record)
    monkeypatch.setattr(
        "core.system_events.get_avatar_skin_block",
        lambda: "Your appearance, from the skin you are wearing at the moment (X): ...",
    )
    await SynthWebUIInterface.sync_avatar_skin_state(fake)
    assert called == []
