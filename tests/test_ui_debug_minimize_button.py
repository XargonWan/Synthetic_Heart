def test_debug_window_uses_native_winbox_controls():
    """The debug module must not inject duplicate header buttons."""
    from pathlib import Path

    q = Path(__file__).parent.parent / "res" / "synth_webui" / "js" / "debug-window.mjs"
    assert q.exists(), f"File not found: {q}"
    qtxt = q.read_text(encoding="utf-8")
    assert "renderHeaderToolsIntoWinBox" not in qtxt, (
        "Debug should not inject extra WinBox header tools"
    )
    assert "synth-debug-minimize-tool" not in qtxt, (
        "Debug should not define a duplicate minimize titlebar tool"
    )
