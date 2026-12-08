def test_raycast_global_is_window_scoped():
    from pathlib import Path
    import re

    p = (
        Path(__file__).parent.parent
        / "core"
        / "webui_templates"
        / "synth_webui_index.html"
    )
    assert p.exists(), f"File not found: {p}"
    txt = p.read_text(encoding="utf-8")
    assert "window.__synthRaycastTargets" in txt, (
        f"window.__synthRaycastTargets not declared in {p}"
    )
    # No bare assignments (not prefixed with window.): they would be a ReferenceError in modules
    m = re.search(r"(?<!window\.)\b__synthRaycastTargets\s*=", txt)
    assert not m, f"Undeclared assignment to __synthRaycastTargets found in {p}"
