from pathlib import Path


def test_webui_loading_overlay_present() -> None:
    """The loading overlay element, CSS, and wiring must be in place so that
    the VRM canvas is hidden behind a 'Summoning <name>' screen while the model
    and animations initialise."""
    html = Path("core/webui_templates/sections/home.html").read_text(encoding="utf-8")
    css = Path("core/webui_templates/synth_webui_shell.html").read_text(
        encoding="utf-8"
    )

    # HTML: overlay element present inside home-vrm
    assert "vrm-loading-overlay" in html, (
        "#vrm-loading-overlay element missing from home.html"
    )
    assert "vrm-loading-name" in html, "#vrm-loading-name span missing from home.html"
    assert "Summoning" in html, "'Summoning' text missing from home.html"

    # CSS: overlay rules present
    assert "#vrm-loading-overlay" in css, "#vrm-loading-overlay CSS missing from shell"
    assert "vrm-loading-spinner" in css, ".vrm-loading-spinner CSS missing from shell"
    assert "vrm-spin" in css, "vrm-spin keyframe missing from shell"
    assert "fade-out" in css, ".fade-out transition class missing from shell"


def test_webui_chat_window_logs_action_state_reception() -> None:
    """Browser logs should show action_state events so THINKING/WRITING are
    diagnosable without inspecting backend container logs."""
    content = Path("res/synth_webui/js/chat-window.mjs").read_text(encoding="utf-8")
    assert "[chat-window] action_state received:" in content
