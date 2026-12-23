"""Add External Endpoint: the providers that are only an OpenAI-compatible or a Claude API are one
button with a dropdown, the others (their own protocol) keep their own."""

from __future__ import annotations

import re
from pathlib import Path

from core.external_endpoints.preset_registry import load_presets

ENGINES_JS = (
    Path(__file__).resolve().parent.parent / "res/synth_webui/js/engines.js"
).read_text(encoding="utf-8")


def plain() -> set[str]:
    return {
        p["provider_id"]
        for p in load_presets()
        if (p.get("category") or "llm") != "tts"
        and p["protocol"] in ("openai", "anthropic")
    }


def test_the_plain_apis_are_the_openai_compatible_ones_and_claude() -> None:
    assert plain() == {
        "openai",
        "xai_grok",
        "openrouter",
        "copilot",
        "ollama",
        "venice",
        "custom",
        "anthropic",
        "chutes",
    }


def test_providers_with_their_own_protocol_keep_their_own_button() -> None:
    own = {
        p["provider_id"]
        for p in load_presets()
        if (p.get("category") or "llm") != "tts"
        and p["protocol"] not in ("openai", "anthropic")
    }
    assert own == {"gemini", "harmonyai"}
    assert not own & plain()


def test_the_picker_draws_one_card_for_the_plain_apis_and_a_dropdown_picks_the_provider() -> (
    None
):
    assert "function isPlainApi(preset)" in ENGINES_JS
    assert "['openai', 'anthropic'].includes(preset.protocol)" in ENGINES_JS
    assert "OpenAI / Claude API" in ENGINES_JS
    assert "ext-ep-family-select" in ENGINES_JS
    # the dropdown chooses among the real presets: nothing is re-declared in the script
    assert "selectPreset(chosen)" in ENGINES_JS
    # step 2 shows or hides the dropdown whenever a preset is selected
    assert "syncFamilySelect(preset);" in ENGINES_JS


# -- the endpoint cards: small, folded, state labels are the buttons -------------------

ENGINES_HTML = (
    Path(__file__).resolve().parent.parent
    / "core/webui_templates/sections/engines.html"
).read_text(encoding="utf-8")


def test_the_voice_manager_dom_is_present_for_the_webui_script() -> None:
    """af48b9d9 removed the voice manager modal with the model manager by accident.

    The script still binds the button and all modal elements, so without the modal every
    Manage Voices click returned early at ``if (!voiceManagerModal) return;``.
    """
    main_js = (
        Path(__file__).resolve().parent.parent / "res/synth_webui/js/main.js"
    ).read_text(encoding="utf-8")
    for element_id in (
        "voice-manager-modal",
        "voice-manager-close",
        "voice-manager-url",
        "voice-manager-add-btn",
        "voice-manager-error",
        "voice-manager-list",
        "voice-manager-row-tpl",
    ):
        assert f'id="{element_id}"' in ENGINES_HTML
        assert f"getElementById('{element_id}')" in main_js
    for class_name in ("vm-name", "vm-lang", "vm-id", "vm-delete-btn"):
        assert f'class="{class_name}' in ENGINES_HTML
        assert f"querySelector('.{class_name}')" in main_js


def _card_template() -> str:
    start = ENGINES_HTML.index('<template id="ext-ep-card-tpl">')
    return ENGINES_HTML[start : ENGINES_HTML.index("</template>", start)]


def test_an_endpoint_card_folds_everything_but_its_header_behind_an_arrow() -> None:
    card = _card_template()
    details = card[
        card.index('<details class="ext-ep-details"') : card.index("</details>")
    ]
    for hidden in (
        "ext-ep-url",
        "ext-ep-capabilities",
        "ext-ep-overrides",
        "ext-ep-model-dropdown",
        "ext-ep-model-test",
        "ext-ep-vision-test",
        "ext-ep-probe-time",
    ):
        assert hidden in details
    header = card[: card.index('<details class="ext-ep-details"')]
    for shown in (
        "ext-ep-icon",
        "ext-ep-label",
        "ext-ep-edit-btn",
        "ext-ep-delete-btn",
    ):
        assert shown in header
    # Folded unless the user opened it: the element carries no ``open`` attribute.
    opening_tag = re.search(r'<details class="ext-ep-details"[^>]*>', card)
    assert opening_tag is not None and " open" not in opening_tag.group(0)


def test_the_enabled_and_probe_labels_are_the_buttons_and_the_old_buttons_are_gone() -> (
    None
):
    card = _card_template()
    assert '<button type="button" class="ext-ep-enabled-badge"' in card
    assert '<button type="button" class="ext-ep-probe-badge"' in card
    assert "ext-ep-toggle-btn" not in card and "ext-ep-probe-btn" not in card
    assert (
        "ext-ep-toggle-btn" not in ENGINES_JS and "ext-ep-probe-btn" not in ENGINES_JS
    )
    assert "enabledBadge.addEventListener('click', () => handleToggle(" in ENGINES_JS
    assert "probeBadge.addEventListener('click', () => handleProbe(" in ENGINES_JS
    # Disabled is red like a failed probe, enabled is green like a good one.
    assert "var(--danger-bg,#721c24)" in ENGINES_JS


def test_a_card_keeps_its_arrow_open_across_the_redraw_and_shows_the_provider_icon() -> (
    None
):
    assert "const _openCards = new Set();" in ENGINES_JS
    assert "details.open = _openCards.has(ep.id);" in ENGINES_JS
    assert "providerIcon(preset ? preset.icon" in ENGINES_JS
    assert (
        "await ensurePresets(); // the card icon comes from the provider's preset"
        in ENGINES_JS
    )


def test_the_engine_configuration_sits_behind_an_advanced_arrow_like_a_plugins() -> (
    None
):
    wrap = ENGINES_HTML[ENGINES_HTML.index('id="cortex-engine-config-wrap"') :]
    toggle = wrap.index('id="engine-config-advanced-toggle"')
    body = wrap.index('id="engine-config-advanced-body"')
    assert 'style="display:none;"' in wrap[body : body + 80]
    # Everything of the configuration is inside the folded body, after the toggle.
    for inside in (
        "engine-config-preset-row",
        "engine-config-scopes-row",
        "engine-config-fields",
        "cortex-engine-config-grammar",
        "cortex-engine-config-save",
    ):
        assert wrap.index(inside) > body > toggle
    # Same look as the plugin settings' Advanced header: a small ▶ that turns, and the label.
    assert 'font-size:0.65rem; transition:transform 0.2s;">▶</span>' in wrap
    assert ">Advanced</span>" in wrap
    assert "Raw keys" not in ENGINES_HTML and "raw keys" not in ENGINES_HTML
    assert "advToggle.addEventListener('click'" in ENGINES_JS
    assert "rotate(90deg)" in ENGINES_JS


MAIN_JS = (
    Path(__file__).resolve().parent.parent / "res/synth_webui/js/main.js"
).read_text(encoding="utf-8")


def test_the_engines_tab_has_no_second_list_of_engine_cards() -> None:
    # The endpoint cards at the top are the engines; the "<Kind> engine: ExternalCortexEngine"
    # blocks under each subsystem only repeated them.
    for kind in ("cortex", "vox", "auris", "iris", "live"):
        assert f'id="components-{kind}-list"' not in ENGINES_HTML
    for call in (
        "renderDetailsList(kindEngines, componentsCortexListEl)",
        "renderDetailsList(initEngines, componentsCortexListEl)",
        "renderDetailsList(toRenderEngines, componentsCortexListEl)",
        "renderDetailsList(data.vox || [], componentsVoxListEl)",
    ):
        assert call not in re.sub(r"\s+", " ", MAIN_JS)
    # The plugins renderer still uses the shared helper.
    assert "renderDetailsList(data.plugins || [], componentsPluginsListEl)" in MAIN_JS


def test_the_live_section_and_its_scope_tick_exist_only_while_a_live_engine_is_registered() -> (
    None
):
    live = ENGINES_HTML[ENGINES_HTML.index('id="live-section"') :]
    assert 'id="live-section" class="engine-route" style="display:none;' in ENGINES_HTML
    assert "live-engine-select" in live
    assert 'id="engine-config-scope-live-wrap" style="display:none;' in ENGINES_HTML
    assert "data.live_available" in MAIN_JS
    assert "liveSection.style.display = liveAvailable ? '' : 'none'" in MAIN_JS


def test_the_scope_overrides_are_a_block_of_their_own_not_a_bordered_strip() -> None:
    start = ENGINES_HTML.index('id="engine-config-scopes-row"')
    row = ENGINES_HTML[
        start : ENGINES_HTML.index("</div>\n                    </div>", start)
    ]
    assert "border:" not in ENGINES_HTML[start : start + 120]
    assert "Scope overrides" in ENGINES_HTML
    assert (
        'id="engine-config-scope-base"' in row
        and 'id="engine-config-scope-live"' in row
    )


def test_each_scope_override_is_on_its_own_line() -> None:
    start = ENGINES_HTML.index('id="engine-config-scopes-row"')
    row = ENGINES_HTML[start : start + 600]
    assert "flex-direction:column" in row and "flex-wrap" not in row


def test_the_vision_prompt_is_behind_advanced_with_a_reset_to_the_default_text() -> (
    None
):
    wrap = ENGINES_HTML[ENGINES_HTML.index('id="iris-prompt-wrap"') :]
    toggle = wrap.index('id="iris-prompt-advanced-toggle"')
    body = wrap.index('id="iris-prompt-advanced-body"')
    assert 'style="display:none;"' in wrap[body : body + 80]
    assert wrap.index('id="iris-default-prompt"') > body > toggle
    assert wrap.index('id="iris-default-prompt-reset"') > body
    assert 'font-size:0.65rem; transition:transform 0.2s;">▶</span>' in wrap
    assert "data.iris_default_prompt_factory" in MAIN_JS
    assert "saveIrisPrompt(factory, 'Reset to the default text.')" in MAIN_JS


def test_the_factory_vision_prompt_is_one_constant_for_the_payload_and_the_reset() -> (
    None
):
    from core.webui import IRIS_FACTORY_PROMPT

    assert "plain conversational text only" in IRIS_FACTORY_PROMPT
    source = (Path(__file__).resolve().parent.parent / "core/webui.py").read_text(
        encoding="utf-8"
    )
    assert '"iris_default_prompt_factory": IRIS_FACTORY_PROMPT' in source


def test_no_route_repeats_the_selected_engine_beside_its_selectors() -> None:
    """The selectors already show the engine and model: no summary line, no info block."""
    assert "components-cortex-summary" not in ENGINES_HTML
    assert "Active engine:" not in MAIN_JS
    for route in ("cortex", "vox", "auris", "iris", "live"):
        assert f"{route}-engine-info" not in ENGINES_HTML
        assert f"{route}-engine-label" not in ENGINES_HTML
        assert f"{route}-engine-description" not in ENGINES_HTML
    assert "cortex-engine-login-state" not in ENGINES_HTML


def test_the_summary_loader_runs_on_the_engines_tab_alone() -> None:
    """Without the old list containers the loader must still run when only the Engines tab
    is open, or its selectors stay empty (opening Engines before Plugins)."""
    start = MAIN_JS.index("async function loadComponentsSummary()")
    guard = MAIN_JS[start : start + 2500]
    assert "document.getElementById('cortex-engine-select')" in guard
    assert "if (!engineSelectsEl &&" in guard


def test_each_route_is_a_block_with_its_icon_and_scope_overrides_have_their_own() -> (
    None
):
    for route in ("cortex", "vox", "auris", "iris", "live", "scopes"):
        assert f'data-route-icon="{route}"' in ENGINES_HTML
    # Cortex, Vox, Auris, Iris, Live: one bordered block each inside Engine Configuration
    assert ENGINES_HTML.count('class="engine-route"') == 5
    assert 'id="live-section" class="engine-route"' in ENGINES_HTML
    # Scope overrides are a card of their own, after the Engine Configuration card
    assert ENGINES_HTML.index("<h2>Engine Configuration</h2>") < ENGINES_HTML.index(
        'id="scope-overrides-card"'
    )
    assert "border-top:1px solid var(--border,#444)" not in ENGINES_HTML
    assert "route(el.dataset.routeIcon" in ENGINES_JS


def test_fish_generation_settings_live_under_vox_not_in_the_endpoint_editor() -> None:
    for element_id in (
        "vox-fish-settings",
        "vox-fish-settings-toggle",
        "vox-fish-settings-summary",
        "vox-fish-settings-body",
        "vox-fish-speed",
        "vox-fish-temperature",
        "vox-fish-top-p",
        "vox-fish-repetition-penalty",
        "vox-fish-top-k",
        "vox-fish-save-btn",
        "vox-fish-status",
    ):
        assert f'id="{element_id}"' in ENGINES_HTML
    assert (
        ENGINES_HTML.index('id="vox-controls"')
        < ENGINES_HTML.index('id="vox-fish-settings"')
        < ENGINES_HTML.index('id="vox-fallback-list"')
    )
    for marker in (
        "async function loadVoxFishSettings()",
        "getElementById('vox-fish-settings')",
        "JSON.stringify({ extra_config: extra })",
        "tts_extra_payload",
        "extra.tts_extra_payload = payload",
    ):
        assert marker in MAIN_JS
    fish = next(p for p in load_presets() if p["provider_id"] == "fish_audio")
    assert not any(
        str(field["key"]).startswith("tts_extra_payload")
        for field in fish["extra_fields"]
    )


def test_saving_only_extra_config_does_not_auto_probe_and_wipe_models() -> None:
    root = Path(__file__).resolve().parent.parent
    webui = (root / "core/webui.py").read_text(encoding="utf-8")
    start = webui.index("async def update_external_endpoint")
    body = webui[start : start + 4500]
    guard = 'if set(data.keys()) <= {"extra_config"}:'
    assert guard in body
    assert body.index(guard) < body.index("probe_data = await self._run_auto_probe")
    fish = next(p for p in load_presets() if p["provider_id"] == "fish_audio")
    model_field = next(f for f in fish["extra_fields"] if f["key"] == "tts_model")
    values = {o["value"] for o in model_field["options"]}
    assert {"s3-pro", "s3-pro-free", "drama-3"} <= values
