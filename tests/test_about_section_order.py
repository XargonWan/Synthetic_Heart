"""About tab: "Support the project" sits right under the logo block, above the stats."""

from __future__ import annotations

import re
from pathlib import Path

ABOUT = (
    Path(__file__).resolve().parent.parent / "core/webui_templates/sections/about.html"
).read_text(encoding="utf-8")


def test_support_the_project_is_right_below_the_logo_block() -> None:
    hero = ABOUT.index('class="about-hero"')
    support = ABOUT.index("Support the project")
    stats = ABOUT.index('class="stats-grid"')
    system = ABOUT.index("<h3>System Information</h3>")
    assert hero < support < stats < system
    assert ABOUT.count("Support the project") == 2  # the heading and the button label


SETTINGS = (
    Path(__file__).resolve().parent.parent
    / "core/webui_templates/sections/settings.html"
).read_text(encoding="utf-8")


def test_the_configuration_card_says_it_holds_every_plugins_variables_in_one_place() -> (
    None
):
    heading = SETTINGS.index("<h2>Configuration</h2>")
    intro = SETTINGS.index('id="config-general-intro"')
    search = SETTINGS.index('id="config-search"')
    assert heading < intro < search
    assert "Every configurable variable of every plugin, in one place" in SETTINGS


def test_advanced_settings_start_folded() -> None:
    html = (
        Path(__file__).resolve().parent.parent
        / "core/webui_templates/sections/settings.html"
    ).read_text(encoding="utf-8")
    body = re.search(r'<div id="config-advanced-body"[^>]*>', html)
    assert body is not None
    assert "display:none" in body.group(0).replace(" ", "")
    assert 'id="config-advanced-toggle"' in html
    # The list and the warning live inside the folded body.
    assert html.index('id="config-advanced-body"') < html.index(
        'id="config-advanced-list"'
    )
    assert html.index('id="config-advanced-body"') < html.index(
        'id="config-advanced-warning"'
    )
