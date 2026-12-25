"""The Cortex engine picker must not look saved when the saved engine is gone."""

from __future__ import annotations

from pathlib import Path

MAIN_JS = (
    Path(__file__).resolve().parent.parent / "res/synth_webui/js/main.js"
).read_text(encoding="utf-8")


def _render_for_cortex_block() -> str:
    start = MAIN_JS.index("const renderForCortex = (kind) => {")
    end = MAIN_JS.index("// --- Searchable model picker", start)
    return MAIN_JS[start:end]


def test_a_missing_saved_engine_leaves_the_picker_unselected() -> None:
    block = _render_for_cortex_block()
    assert "engines.length > 0 && !engines.some((engine) => engine.active)" in block
    assert "Select a Cortex engine" in block
    assert "placeholder.disabled = true" in block
    assert "placeholder.selected = true" in block


def test_the_placeholder_precedes_the_real_engines() -> None:
    block = _render_for_cortex_block()
    assert block.index("Select a Cortex engine") < block.index("engines.forEach")
