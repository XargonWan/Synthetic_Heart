"""``core.audio_info``: the length of an audio file, told once by the Core."""

from __future__ import annotations

import shutil
import subprocess
import wave
from pathlib import Path

import pytest

from core.audio_info import duration_seconds

FFMPEG = shutil.which("ffmpeg")


def make_wav(path: Path, seconds: float, rate: int = 16_000) -> Path:
    with wave.open(str(path), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(rate)
        clip.writeframes(b"\x00\x00" * int(seconds * rate))
    return path


def test_a_wav_is_measured_without_any_tool(tmp_path: Path) -> None:
    assert duration_seconds(make_wav(tmp_path / "a.wav", 2.5)) == 2.5


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")
@pytest.mark.parametrize("codec", [["-c:a", "libopus"], ["-c:a", "libvorbis"]])
def test_an_ogg_is_measured_from_its_own_pages(
    tmp_path: Path, codec: list[str]
) -> None:
    source = make_wav(tmp_path / "a.wav", 3.0, rate=48_000)
    target = tmp_path / "a.ogg"
    subprocess.run(
        [FFMPEG, "-y", "-i", str(source), *codec, str(target)],  # type: ignore[list-item]
        capture_output=True,
        check=True,
    )
    assert duration_seconds(target) == pytest.approx(3.0, abs=0.05)


@pytest.mark.skipif(shutil.which("ffprobe") is None, reason="ffprobe is not installed")
def test_another_format_is_asked_of_ffprobe(tmp_path: Path) -> None:
    source = make_wav(tmp_path / "a.wav", 2.0)
    target = tmp_path / "a.mp3"
    subprocess.run(
        [FFMPEG, "-y", "-i", str(source), str(target)],  # type: ignore[list-item]
        capture_output=True,
        check=True,
    )
    assert duration_seconds(target) == pytest.approx(2.0, abs=0.2)


@pytest.mark.parametrize("name", ["missing.ogg", "missing.wav", "missing.mp3"])
def test_a_missing_file_is_unknown_not_an_error(tmp_path: Path, name: str) -> None:
    assert duration_seconds(tmp_path / name) is None


def test_a_file_that_is_not_what_its_name_says_is_unknown(tmp_path: Path) -> None:
    for name in ("x.ogg", "x.wav"):
        (tmp_path / name).write_bytes(b"not audio at all" * 10)
        assert duration_seconds(tmp_path / name) is None


def test_an_empty_clip_has_no_length(tmp_path: Path) -> None:
    assert duration_seconds(make_wav(tmp_path / "e.wav", 0.0)) is None


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")
class TestWaveform:
    def test_it_follows_the_loudness_along_the_clip(self, tmp_path: Path) -> None:
        from core.audio_info import waveform

        # One second of silence, then one of a loud tone.
        rate = 8_000
        path = tmp_path / "w.wav"
        with wave.open(str(path), "wb") as clip:
            clip.setnchannels(1)
            clip.setsampwidth(2)
            clip.setframerate(rate)
            quiet = b"\x00\x00" * rate
            loud = b"\xff\x3f\x01\xc0" * (rate // 2)
            clip.writeframes(quiet + loud)
        bars = waveform(path, 8)
        assert bars is not None and len(bars) == 8
        assert max(bars) == 255
        assert bars[0] == 0 and bars[-1] == 255  # silent first, loud last
        assert all(0 <= v <= 255 for v in bars)

    def test_silence_is_all_zeros_not_an_error(self, tmp_path: Path) -> None:
        from core.audio_info import waveform

        assert waveform(make_wav(tmp_path / "s.wav", 1.0), 4) == [0, 0, 0, 0]

    def test_a_file_that_is_not_audio_has_none(self, tmp_path: Path) -> None:
        from core.audio_info import waveform

        (tmp_path / "x.wav").write_bytes(b"not audio" * 10)
        assert waveform(tmp_path / "x.wav") is None
        assert waveform(tmp_path / "missing.ogg") is None
