"""The Persona tab (formerly Skins): its place in the menu and what it holds."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHELL = (ROOT / "core/webui_templates/synth_webui_shell.html").read_text(
    encoding="utf-8"
)
SKINS = (ROOT / "core/webui_templates/sections/skins.html").read_text(encoding="utf-8")
SETTINGS = (ROOT / "core/webui_templates/sections/settings.html").read_text(
    encoding="utf-8"
)
MAIN_JS = (ROOT / "res/synth_webui/js/main.js").read_text(encoding="utf-8")


def _nav() -> str:
    start = SHELL.index('<nav class="main-nav"')
    return SHELL[start : SHELL.index("</nav>", start)]


def test_menu_order_and_the_tab_is_called_persona() -> None:
    nav = _nav()
    tokens = re.findall(r'data-tab="(\w+)"', nav)
    assert "nav-sep" not in SHELL
    assert tokens == [
        "home",
        "skins",
        "history",
        "plugins",
        "engines",
        "settings",
        "logs",
        "about",
    ]
    assert "<span>Persona</span>" in nav
    assert "<span>Skins</span>" not in nav


def test_more_menu_is_placed_after_settings() -> None:
    js = (ROOT / "res/synth_webui/js/extension_slots.js").read_text(encoding="utf-8")
    assert "nav.insertBefore(button, nav.querySelector('[data-tab=\"logs\"]'))" in js


def test_persona_tab_holds_name_avatar_and_appearance() -> None:
    for ident in (
        "persona-name-card",
        "persona-avatar-card",
        "persona-appearance-card",
        "persona-name-input",
        "persona-avatar-host",
        "persona-appearance-input",
    ):
        assert f'id="{ident}"' in SKINS
    assert "config-accent" not in SETTINGS
    assert "config-accent" not in MAIN_JS


def test_settings_list_leaves_out_what_the_persona_tab_draws() -> None:
    assert "item.key === 'SYNTH_NAME'" in MAIN_JS
    assert "item.ui_type === 'avatar'" in MAIN_JS
    assert "item.key === 'WEBUI_ACCENT_COLOR'" in MAIN_JS
    skins_js = (ROOT / "res/synth_webui/js/skins.js").read_text(encoding="utf-8")
    assert "mountPersonaCards" in skins_js


def test_accent_buttons_use_the_standard_pill_style() -> None:
    assert "applyBtn.className = 'pill pill-accent'" in MAIN_JS
    assert "cancelBtn.className = 'pill'" in MAIN_JS
    assert "resetBtn.className = 'pill'" in MAIN_JS


def test_every_section_button_carries_a_style_class() -> None:
    """A bare ``<button>`` is the browser's grey default; normal buttons are ``.pill``."""
    bare: list[str] = []
    for path in sorted((ROOT / "core/webui_templates/sections").glob("*.html")):
        for match in re.finditer(r"<button\b[^>]*>", path.read_text(encoding="utf-8")):
            tag = match.group(0)
            if 'class="' not in tag:
                bare.append(f"{path.name}: {tag[:80]}")
    # The URL padlock is a small icon button with its own inline look.
    bare = [b for b in bare if "ext-ep-url-unlock-btn" not in b]
    assert bare == []


def test_skin_cards_fold_the_details_under_more() -> None:
    js = (ROOT / "res/synth_webui/js/skins-ui.js").read_text(encoding="utf-8")
    # Activate sits in the title row, next to the name; no "Has VRM" button
    assert "skin-title-row" in js and "skin-activate" in js
    assert "Has VRM" not in js
    # Metadata and the editor buttons live in a "More" that starts closed
    assert "details" in js and "'More'" in js
    assert "more.open = _openSkins.has(moreKey)" in js
    assert "more.appendChild(meta); more.appendChild(actions2)" in js


def test_the_name_card_comes_before_the_skins_card() -> None:
    assert SKINS.index('id="persona-name-card"') < SKINS.index("<h2>Skins</h2>")
    assert SKINS.index("<h2>Skins</h2>") < SKINS.index('id="persona-avatar-card"')


def test_content_blocks_have_a_width_limit_and_are_centred() -> None:
    rule = re.search(r"\n        \.settings-grid \{(.*?)\}", SHELL, re.S)
    assert rule is not None
    assert "max-width: var(--content-max-width, 1400px)" in rule.group(1)
    assert "margin-inline: auto" in rule.group(1)


def test_the_add_endpoint_dialog_fits_a_phone() -> None:
    html = (ROOT / "core/webui_templates/sections/engines.html").read_text(
        encoding="utf-8"
    )
    assert "min-width:440px" not in html
    assert "min-width:min(440px,100%)" in html
    assert "min-width:360px" not in html and "min-width:320px" not in html


def test_the_chat_opens_tall_and_on_the_newest_message() -> None:
    """The chat window is 70% of the viewport at least, also when it is opened from the dock
    with a small saved size, and its history is scrolled to the end."""
    chat = Path("res/synth_webui/js/chat-window.mjs").read_text(encoding="utf-8")
    main = Path("res/synth_webui/js/main.js").read_text(encoding="utf-8")
    assert "vh * 0.7)" in chat and "vh * 0.75)" in chat
    assert "const comfortH = _chatComfortHeight();" in chat
    assert (
        "onrestored: () => { _enforceChatMinHeight(winbox); _scrollChatToEnd(); }"
        in chat
    )
    assert "opts.onrestored()" in main


def test_buttons_in_the_highlight_colour_take_their_text_from_the_accent_contrast() -> (
    None
):
    """A fixed white text on a light accent is unreadable: --accent-contrast follows the
    accent's luminance (pickAccentContrastFromHex), so every accent-filled rule uses it."""
    pattern = re.compile(r"\{([^{}]*)\}")
    for path in list(Path("core/webui_templates").rglob("*.html")):
        text = path.read_text(encoding="utf-8")
        for match in pattern.finditer(text):
            body = match.group(1)
            if re.search(r"background(-color)?:\s*var\(--accent\)\s*;", body):
                assert not re.search(
                    r"(?<![-\w])color:\s*(#fff\b|#ffffff|white)", body
                ), (
                    path.name,
                    body.strip()[:80],
                )


def test_every_action_button_is_a_pill() -> None:
    """One button style: the old per-section classes (btn-ghost, primary, calendar-action-btn,
    filter-refresh-btn, ...) are gone; menu tabs, chat controls and status badges stay."""
    legacy = (
        "btn-ghost",
        "calendar-action-btn",
        "calendar-nav-btn",
        "filter-refresh-btn",
        "pagination-btn",
        "history-delete-btn\\b(?![^>]*pill)",
        "goal-delete-btn\\b(?![^>]*pill)",
    )
    sources = [
        *Path("core/webui_templates/sections").glob("*.html"),
        Path("core/webui_templates/synth_webui_shell.html"),
        *Path("res/synth_webui/js").glob("*.js"),
        *Path("res/synth_webui/js").glob("*.mjs"),
    ]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"<button\b[^>]*>", text):
            tag = match.group(0)
            if "pill" in tag:
                continue
            assert not re.search(
                r'class="(?:[^"]*\s)?(btn-ghost|primary|ghost)(?:\s[^"]*)?"', tag
            ), (path.name, tag[:90])
            for name in legacy[1:5]:
                assert name not in tag, (path.name, tag[:90])
        assert (
            "className = 'btn-ghost'" not in text
            and "className='btn-ghost'" not in text
        ), path.name


def test_the_catalog_is_a_list_and_a_detail_view_on_a_phone() -> None:
    store = Path("res/synth_webui/js/extension_store.js").read_text(encoding="utf-8")
    shell = Path("core/webui_templates/synth_webui_shell.html").read_text(
        encoding="utf-8"
    )
    assert "mobile-detail-open" in store and "plugin-detail-back" in store
    assert (
        ".catalog-two-col.mobile-detail-open .catalog-col-left { display: none; }"
        in shell
    )
    assert "let lastError = ''" in store
