"""The debug window shows the emotions the Karada state server holds."""

from __future__ import annotations

from pathlib import Path

DEBUG_WINDOW = (
    Path(__file__).resolve().parent.parent
    / "res"
    / "synth_webui"
    / "js"
    / "debug-window.mjs"
).read_text(encoding="utf-8")


def test_feelings_come_from_the_karada_state_server() -> None:
    """The avatar's state has no ``feelings`` field, so ``_lastFeelings`` is never filled and the
    sliders were all 0: the window polls the server instead."""
    assert "/api/karada/state/face" in DEBUG_WINDOW
    assert "window.__synth_upstream_feelings = data;" in DEBUG_WINDOW
    assert "const upstreamFeeling = (key) =>" in DEBUG_WINDOW


def test_no_reader_of_the_feelings_is_left_on_the_empty_field() -> None:
    """The two places that show a value (the slider start and the live column) go through
    ``upstreamFeeling``, not through the field the server never sends."""
    assert "_lastFeelings[k]" not in DEBUG_WINDOW
    assert "_lastFeelings[r.key]" not in DEBUG_WINDOW
    assert "upstreamFeeling(k)" in DEBUG_WINDOW
    assert "upstreamFeeling(r.key)" in DEBUG_WINDOW
