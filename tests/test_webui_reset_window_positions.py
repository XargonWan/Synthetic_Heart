from pathlib import Path


def test_reset_window_positions_defined():
    content = Path("res/synth_webui/js/ui-helpers.js").read_text(encoding="utf-8")
    assert "function resetWindowPositions" in content
    # Ensure old malformed snippet not present
    assert "raw || ek" not in content
    assert "if (btn) { btn.style.display = " not in content


def test_resize_helpers_and_defaults_present():
    helper_content = Path("res/synth_webui/js/ui-helpers.js").read_text(
        encoding="utf-8"
    )
    assert "window.applyDefaultWindowPositions" in helper_content
