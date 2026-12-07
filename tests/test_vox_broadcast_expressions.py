"""A clip played on the stage (``voice.play``, the radio) carries the face tags of what is said: the caption is
clean and her face follows them, as in a normal voice message."""

from __future__ import annotations

import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import plugins.vox_plugin as vox_mod

VoxPlugin = vox_mod.VoxPlugin


class Karada:
    def __init__(self) -> None:
        self.audio: list[dict[str, Any]] = []

    def has_connected_clients(self) -> bool:
        return True

    async def broadcast_audio(self, **kw: Any) -> None:
        self.audio.append(kw)


def _clip(tmp: Path) -> Path:
    path = tmp / "clip.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 8000)  # one second
    return path


@pytest.fixture
def stage(monkeypatch: pytest.MonkeyPatch) -> tuple[Karada, list[tuple[Any, ...]]]:
    import core.animation_handler as ah

    karada = Karada()
    monkeypatch.setattr(ah, "get_karada_state_server", lambda: karada)
    monkeypatch.setitem(
        vox_mod.INTERFACE_REGISTRY,
        "synth_webui",
        SimpleNamespace(send_tts_audio=lambda *a, **k: None),
    )
    monkeypatch.setattr(
        vox_mod.VOX_REGISTRY,
        "load_engine",
        lambda name: (_ for _ in ()).throw(RuntimeError("no engine")),
    )
    timelines: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        VoxPlugin,
        "_schedule_expression_timeline",
        lambda self, *a: timelines.append(a),
        raising=False,
    )
    return karada, timelines


def _me() -> Any:
    return VoxPlugin.__new__(VoxPlugin)


@pytest.mark.asyncio
async def test_the_caption_has_no_face_tags_and_her_face_follows_them(
    stage: tuple[Karada, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    karada, timelines = stage
    me = _me()
    me._active_engine_name = "none"
    delivered = await me.broadcast_audio_to_webui(
        str(_clip(tmp_path)), text="Hello [em_happy] there."
    )
    assert delivered is True
    [sent] = karada.audio
    assert sent["text"] == "Hello there." and sent["audio_duration_s"] == pytest.approx(
        1.0
    )
    [(events, caption, scheduled_at, seconds)] = timelines
    assert (
        events
        and caption == "Hello  there."
        and scheduled_at is None
        and seconds == pytest.approx(1.0)
    )


@pytest.mark.asyncio
async def test_a_caption_without_tags_is_passed_on_as_it_is(
    stage: tuple[Karada, list[tuple[Any, ...]]], tmp_path: Path
) -> None:
    karada, timelines = stage
    me = _me()
    me._active_engine_name = "none"
    assert (
        await me.broadcast_audio_to_webui(str(_clip(tmp_path)), text="Just words.")
        is True
    )
    assert karada.audio[0]["text"] == "Just words." and timelines == []
    karada.audio.clear()
    assert await me.broadcast_audio_to_webui(str(_clip(tmp_path))) is True
    assert karada.audio[0]["text"] is None and timelines == []
