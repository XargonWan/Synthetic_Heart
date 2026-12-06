"""How long an audio file lasts.

A voice message needs its duration: the chat clients show it before the file is downloaded,
and Discord and Matrix refuse or mis-show a voice message without one. The Core knows it once,
when it hands a file to an interface, so no interface has to measure it again.

Ogg (Opus and Vorbis) and WAV are read here in pure Python, so the common cases (a spoken
reply, a converted voice note) need no tool; anything else is asked of ``ffprobe`` when it is
installed. ``None`` when the length cannot be told: the caller then sends the file without one.
"""

from __future__ import annotations

import array
import shutil
import struct
import subprocess
import wave
from pathlib import Path

PROBE_TIMEOUT_SEC = 10
_TAIL_BYTES = 64 * 1024  # the last Ogg page is within this much of the end
_OPUS_RATE = 48_000  # an Opus granule position always counts samples at 48 kHz


def duration_seconds(path: Path | str) -> float | None:
    """The length of the audio file at ``path`` in seconds, or ``None`` when unknown."""
    source = Path(path)
    try:
        suffix = source.suffix.lower()
        if suffix in (".ogg", ".opus", ".oga"):
            found = _ogg_seconds(source)
        elif suffix in (".wav", ".wave"):
            found = _wav_seconds(source)
        else:
            found = None
        if found is None:
            found = _probe_seconds(source)
    except (OSError, ValueError, struct.error, wave.Error, EOFError):
        return None
    if found is None or not found > 0:
        return None
    return round(found, 3)


def _wav_seconds(path: Path) -> float | None:
    with wave.open(str(path), "rb") as clip:
        rate = clip.getframerate()
        return clip.getnframes() / rate if rate else None


def _ogg_seconds(path: Path) -> float | None:
    """From the granule position of the last page, and the stream's own header for its rate."""
    with path.open("rb") as handle:
        head = handle.read(4096)
        size = path.stat().st_size
        handle.seek(max(0, size - _TAIL_BYTES))
        tail = handle.read()
    rate, pre_skip = _OPUS_RATE, 0
    marker = head.find(b"OpusHead")
    if marker >= 0:
        pre_skip = struct.unpack_from("<H", head, marker + 10)[0]
    else:
        marker = head.find(b"\x01vorbis")
        if marker < 0:
            return None
        rate = struct.unpack_from("<I", head, marker + 12)[0]
    at = tail.rfind(b"OggS")
    if at < 0 or len(tail) < at + 14:
        return None
    granule = struct.unpack_from("<q", tail, at + 6)[0]
    if granule <= 0 or rate <= 0:
        return None
    return max(granule - pre_skip, 0) / rate


def _probe_seconds(path: Path) -> float | None:
    tool = shutil.which("ffprobe")
    if tool is None:
        return None
    done = subprocess.run(
        [
            tool,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        timeout=PROBE_TIMEOUT_SEC,
        check=False,
    )
    if done.returncode != 0:
        return None
    return float(done.stdout.decode().strip() or 0) or None


WAVEFORM_BARS = 64
_WAVEFORM_RATE = 8_000  # samples a second the loudness is read at
_WAVEFORM_MAX_SECONDS = 600
_WAVEFORM_TIMEOUT_SEC = 30


def waveform(path: Path | str, bars: int = WAVEFORM_BARS) -> list[int] | None:
    """The loudness of the audio file along its length: ``bars`` values from 0 to 255 (the
    loudest stretch is 255), or ``None`` when the file cannot be read.

    Voice-message players draw it (Discord asks for one with every voice message). It is
    decoded with ``ffmpeg`` to mono 16-bit samples, so any format it reads works; ``None`` when
    it is not installed."""
    tool = shutil.which("ffmpeg")
    if tool is None or bars < 1:
        return None
    try:
        done = subprocess.run(
            [
                tool,
                "-v",
                "error",
                "-t",
                str(_WAVEFORM_MAX_SECONDS),
                "-i",
                str(path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                str(_WAVEFORM_RATE),
                "-f",
                "s16le",
                "-",
            ],
            capture_output=True,
            timeout=_WAVEFORM_TIMEOUT_SEC,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    samples = array.array("h")
    if done.returncode != 0 or len(done.stdout) < 2:
        return None
    samples.frombytes(done.stdout[: len(done.stdout) // 2 * 2])
    if not samples:
        return None
    size = max(1, len(samples) // bars)
    peaks = [
        max(abs(v) for v in samples[i * size : (i + 1) * size] or [0])
        for i in range(bars)
    ]
    loudest = max(peaks)
    if loudest == 0:
        return [0] * bars
    return [round(peak * 255 / loudest) for peak in peaks]
