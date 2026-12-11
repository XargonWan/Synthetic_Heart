"""Every provider preset has a drawn mark, not an emoji."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICONS_JS = (ROOT / "res/synth_webui/js/provider-icons.js").read_text(encoding="utf-8")
ENGINES_JS = (ROOT / "res/synth_webui/js/engines.js").read_text(encoding="utf-8")


def _known_marks() -> set[str]:
    brand = re.search(r"const BRAND = \{(.*?)\n    \};", ICONS_JS, re.S)
    glyph = re.search(r"const GLYPH = \{(.*?)\n    \};", ICONS_JS, re.S)
    alias = re.search(r"const ALIAS = \{(.*?)\};", ICONS_JS, re.S)
    assert brand and glyph and alias
    names = set(re.findall(r"^\s{8}(\w+):", brand.group(1), re.M))
    names |= set(re.findall(r"^\s{8}(\w+):", glyph.group(1), re.M))
    names |= set(re.findall(r"(\w+):\s*'", alias.group(1)))
    return names


def test_every_preset_icon_has_a_mark() -> None:
    icons = {
        json.loads(path.read_text(encoding="utf-8")).get("icon")
        for path in (ROOT / "providers").glob("*.json")
    }
    assert icons
    assert icons <= _known_marks()


def test_engines_tab_draws_svg_marks_not_emoji() -> None:
    assert "window.SynthProviderIcons" in ENGINES_JS
    assert "iconEl.innerHTML = providerIcon(" in ENGINES_JS
    for emoji in ("🟢", "🟠", "🦙", "🐟"):
        assert emoji not in ENGINES_JS
    shell = (ROOT / "core/webui_templates/synth_webui_shell.html").read_text(
        encoding="utf-8"
    )
    assert shell.index("/js/provider-icons.js") < shell.index("/js/engines.js")
