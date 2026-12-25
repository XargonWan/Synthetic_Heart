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
    assert "const active = engines.find(e => e.active) || null;" in block


def test_the_placeholder_precedes_the_real_engines() -> None:
    block = _render_for_cortex_block()
    assert block.index("Select a Cortex engine") < block.index("engines.forEach")


def test_scope_and_summary_changes_do_not_keep_old_save_targets() -> None:
    import pytest

    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as pw:
        import os

        try:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
        except playwright.Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Chromium is not installed")
            raise
        page = browser.new_page()
        page.set_content("""
            <select id="cortex-kind-select"></select><select id="cortex-engine-select"></select>
            <div id="cortex-model-picker"><input id="cortex-model-search">
            <div id="cortex-model-dropdown"></div></div>
            <div id="cortex-engine-config-wrap"><button id="cortex-engine-config-save"></button></div>
        """)
        editor = MAIN_JS[
            MAIN_JS.index("function initEngineConfigEditor()") : MAIN_JS.index(
                "async function loadComponentsSummary()"
            )
        ]
        selector = MAIN_JS[
            MAIN_JS.index("const cortexKindSelect =") : MAIN_JS.index(
                "// Shared config-row builder"
            )
        ]
        page.add_script_tag(
            content=editor
            + """
            const requests = [], _engineCfgPresets = [{}];
            let _engineCfgActive = null;
            function renderEngineConfigForm(engine) { _engineCfgActive = engine; }
            function collectEngineConfig() { return {}; }
            window.fetch = async (url, opts) => {
                requests.push([url, JSON.parse(opts.body)]);
                return {ok:true, json:async () => ({})};
            };
            function refresh(name) {
                const engine = {name, active:true, endpoint_id:1, is_external:true,
                                supported_models:['one','two'], current_model:'one'};
                const data = {cortex:{available_kinds:['a','b'], active_kind:'a',
                    active_engine:'missing', by_cortex:{a:[engine], b:[{...engine,name:'missing',active:false}]}}};
        """
            + selector
            + "}"
        )
        page.evaluate("refresh('old')")
        model = page.locator("#cortex-model-search")
        model.focus()
        page.evaluate(
            "window.oldRow = document.querySelector('#cortex-model-dropdown').firstChild"
        )
        scope = page.locator("#cortex-kind-select")
        scope.select_option("b")
        assert page.input_value("#cortex-engine-select") == ""
        assert model.is_hidden() and model.input_value() == ""
        assert page.evaluate("_engineCfgActive") is None
        page.evaluate("document.querySelector('#cortex-engine-config-save').click()")
        model.dispatch_event("keydown", {"key": "Enter"})
        page.evaluate("oldRow.dispatchEvent(new MouseEvent('mousedown'))")
        assert page.evaluate("requests") == []
        page.evaluate("refresh('new')")
        scope.select_option("b")
        scope.select_option("a")
        model.fill("two")
        model.press("Enter")
        assert page.evaluate("requests") == [
            ["/api/components/cortex/model", {"engine": "new", "model": "two"}]
        ]
        browser.close()
