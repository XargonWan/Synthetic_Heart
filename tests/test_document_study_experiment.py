"""The document-study experiment script, with a stand-in for the engine."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts" / "document_study_experiment.py"
)
spec = importlib.util.spec_from_file_location("document_study_experiment", SCRIPT)
assert spec and spec.loader
exp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exp)


def args(tmp_path: Path, **kw: object) -> argparse.Namespace:
    book = tmp_path / "book.txt"
    if not book.exists():
        book.write_text(
            "\n\n".join(f"Chapter text {n}. " + "word " * 300 for n in range(12))
        )
    base = dict(
        document=str(book),
        out=str(tmp_path / "out"),
        skill_dir=str(tmp_path),
        section_chars=1000,
        detail=3,
        whole=2,
        seed=1,
        llm_url="",
        model="x",
        plan=False,
    )
    base.update(kw)
    return argparse.Namespace(**base)


class Engine:
    """Answers like a model would: JSON where asked, the gold answer when it has the text."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, prompt: str) -> str:
        self.calls += 1
        if "Reply with JSON only" in prompt and "ONE question" in prompt:
            return '{"question": "What happens?", "answer": "word"}'
        if "Reply with JSON only" in prompt:  # the judge
            return '{"correct": %s}' % ("true" if "ANSWER: word" in prompt else "false")
        if "Answer briefly" in prompt:
            return "word" if "THE ORIGINAL TEXT" in prompt else "I do not know"
        return "notes " * 10


def test_windows_cut_at_a_paragraph_and_keep_every_character() -> None:
    text = "\n\n".join("x" * 400 for _ in range(10))
    parts = exp.windows(text, 1000)
    assert all(p["text"].endswith("x") for p in parts)
    assert "".join(p["text"].replace("\n", "") for p in parts) == text.replace("\n", "")
    assert max(len(p["text"]) for p in parts) <= 1000


def test_wilson_is_wide_for_few_questions() -> None:
    low, high = exp.wilson(3, 4)
    assert low < 0.35 and high > 0.9 and exp.wilson(0, 0) == (0.0, 0.0)


def test_plan_counts_the_calls_and_does_not_ask(tmp_path: Path, capsys) -> None:
    engine = Engine()
    assert exp.run(args(tmp_path, plan=True), engine) == 0
    assert engine.calls == 0
    assert "LLM calls" in capsys.readouterr().out


def test_a_run_reports_the_three_conditions_and_resumes_from_its_cache(
    tmp_path: Path,
) -> None:
    engine = Engine()
    assert exp.run(args(tmp_path), engine) == 0
    out = tmp_path / "out"
    report = (out / "report.txt").read_text()
    # the stand-in knows the answer only when it is given the original text
    assert "notes+section" in report and "[whole]" in report
    lines = {line.split()[0]: line for line in report.splitlines() if "correct" in line}
    assert lines["notes+section"].split("correct")[0].split()[-1].split("/")[0] != "0"
    assert json.loads((out / "notes.json").read_text())["overview"]
    first = engine.calls
    assert first > 0
    # the same run again costs nothing: everything was cached
    again = Engine()
    exp.run(args(tmp_path), again)
    # (the cache is keyed by the prompt, but the script builds a new Cache over the same file)
    assert again.calls == 0


@pytest.mark.parametrize("failures", [1, 2])
def test_a_dropped_call_is_retried(tmp_path: Path, monkeypatch, failures: int) -> None:
    monkeypatch.setattr(exp.time, "sleep", lambda s: None)
    left = {"n": failures}

    def flaky(prompt: str) -> str:
        if left["n"]:
            left["n"] -= 1
            raise OSError("RemoteDisconnected")
        return "ok"

    cache = exp.Cache(tmp_path / "c.json", flaky)
    assert cache.ask("hello") == "ok" and cache.calls == 1
