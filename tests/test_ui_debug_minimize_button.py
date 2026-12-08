def test_debug_window_uses_native_winbox_controls():
    """Index should load the debug module, and the module should not inject duplicate header buttons."""
    from pathlib import Path

    p = (
        Path(__file__).parent.parent
        / "core"
        / "webui_templates"
        / "synth_webui_index.html"
    )
    assert p.exists(), f"Template not found: {p}"
    txt = p.read_text(encoding="utf-8")
    assert (
        "/js/debug-window.mjs" in txt
        or "/res/synth_webui/js/debug-window.mjs" in txt
        or "debug-window.mjs" in txt
    ), "Index should load debug-window module"

    # Verify the module provides the Minimize tool in its header tools
    q = Path(__file__).parent.parent / "res" / "synth_webui" / "js" / "debug-window.mjs"
    assert q.exists(), f"File not found: {q}"
    qtxt = q.read_text(encoding="utf-8")
    assert "renderHeaderToolsIntoWinBox" not in qtxt, (
        "Debug should not inject extra WinBox header tools"
    )
    assert "synth-debug-minimize-tool" not in qtxt, (
        "Debug should not define a duplicate minimize titlebar tool"
    )
