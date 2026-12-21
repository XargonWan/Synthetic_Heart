"""``*_FALLBACK_ENGINES``: an engine, or an engine with the model it runs with."""

from __future__ import annotations

import inspect
from pathlib import Path

from core.config import parse_fallback_engines, parse_fallback_entries
from core.external_endpoints.bridges.auris_bridge import ExternalAurisEngine

ROOT = Path(__file__).resolve().parent.parent
MAIN_JS = (ROOT / "res/synth_webui/js/main.js").read_text(encoding="utf-8")


def test_an_entry_is_an_engine_name_or_an_engine_with_its_model() -> None:
    raw = '["a", {"engine": "b", "model": "m"}, {"engine": "c"}, "a", "", "disabled"]'
    assert parse_fallback_entries(raw) == [("a", None), ("b", "m"), ("c", None)]
    assert parse_fallback_engines(raw) == ["a", "b", "c"]
    assert parse_fallback_entries("not json") == []
    assert parse_fallback_entries('{"engine": "x"}') == []


def test_the_external_stt_engine_takes_a_model_pin() -> None:
    assert "model" in inspect.signature(ExternalAurisEngine.transcribe).parameters


def test_every_fallback_list_picks_a_model_among_the_ones_its_engine_lists() -> None:
    assert "modelsFor" in MAIN_JS
    for route, source in (
        ("VOX", "modelsOfEngine(data.vox)"),
        ("AURIS", "modelsOfEngine(data.auris)"),
        ("IRIS", "modelsOfEngine(data.iris)"),
    ):
        assert f"configKey: '{route}_FALLBACK_ENGINES'" in MAIN_JS
        assert source in MAIN_JS
    assert "modelsFor: (name) => cortexScopeModels[name] || []" in MAIN_JS
    # The stored item is the bare name, or {engine, model} once a model is chosen.
    assert "e.model ? { engine: e.engine, model: e.model } : e.engine" in MAIN_JS
