#!/usr/bin/env python3
"""Do layered notes help a model that cannot hold a whole book? (design note: document_study_design)

A person sends a novel; the synth reads it a part at a time. The idea under test is *notes per
chapter plus a summary of the whole*, kept as memory, with the original text of one chapter
reopened on demand. This script measures whether that helps before anything is built:

1. the text is split into sections (the document skill's own splitter, or fixed windows cut at a
   paragraph when the text has no usable headings);
2. every section is summarised (the *notes*) and the notes are folded into an *overview*;
3. questions are written from the **raw text**, never from the notes, so the notes are not
   favoured by construction: ``detail`` questions need one section, ``whole`` questions need two
   sections far apart;
4. each question is answered under three conditions and judged against the answer the text gave:

   ``none``           the question alone (what the model already knows about it: the floor)
   ``notes``          overview + every section's notes (what the synth would recall)
   ``notes+section``  the same, plus the raw text of the section(s) the question is about
                      (what it would have after reopening the right chapter)

Everything an LLM produced is cached in ``--out`` so a re-run costs nothing and a crash resumes.
The engine is shared with production and drops under load: calls are serial and retried.

    uv run python scripts/document_study_experiment.py book.odt --out ~/book-gate --plan
    uv run python scripts/document_study_experiment.py book.odt --out ~/book-gate

Reading an ODT/EPUB/... needs the document skill's modules (``--skill-dir``, default the
official plugins checkout). A turn on the web engine takes about 45 seconds: ``--plan`` prints
how many calls a run makes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
import sys
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_SKILL_DIR = (
    Path.home() / "gits/synthetic-heart-official-plugins/extensions/document_skill"
)
SECONDS_PER_CALL = 45
CONDITIONS = ("none", "notes", "notes+section")

LLM = Callable[[str], str]


def load_text(path: Path, skill_dir: Path) -> tuple[str, Any]:
    """``(text, documents_module_or_None)``: the whole text of ``path``."""
    if path.suffix.lower() in (".txt", ".md", ".markdown"):
        return path.read_text(encoding="utf-8", errors="replace"), None
    sys.path.insert(0, str(skill_dir))
    try:
        import documents  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(skill_dir))
    text, failure = documents.whole_text(path)
    if failure:
        raise SystemExit(f"cannot read {path}: {failure}")
    return text, documents


def windows(text: str, size: int) -> list[dict[str, str]]:
    """Fixed windows of about ``size`` characters, cut at a paragraph (or a line) end."""
    sections: list[dict[str, str]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            floor = start + size * 3 // 5
            for separator in ("\n\n", "\n", ". "):
                found = text.rfind(separator, floor, end)
                if found != -1:
                    end = found + len(separator)
                    break
        piece = text[start:end].strip()
        if piece:
            sections.append({"title": f"Part {len(sections) + 1}", "text": piece})
        start = end
    return sections


def split(text: str, documents: Any, size: int) -> tuple[list[dict[str, str]], str]:
    """``(sections, how)``. A text with real headings is cut there; otherwise by windows."""
    if documents is not None:
        found = documents.detect_sections(text, max_sections=500)
        sizes = [len(s["text"]) for s in found]
        if len(found) >= 3 and sizes and max(sizes) <= size * 4:
            return found, "headings"
    return windows(text, size), "windows"


def wilson(hits: int, n: int) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    z = 1.96
    p = hits / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def parse_json(text: str) -> Any:
    for pattern in (r"\{.*\}", r"\[.*\]"):
        match = re.search(pattern, text, re.S)
        if match:
            try:
                return json.loads(match.group(0))
            except ValueError:
                continue
    return None


class Cache:
    """Everything an LLM said, by what it was asked: a crash resumes, a re-run is free."""

    def __init__(self, path: Path, llm: LLM, retries: int = 3) -> None:
        self.path, self.llm, self.retries = path, llm, retries
        self.data: dict[str, str] = (
            json.loads(path.read_text()) if path.exists() else {}
        )
        self.calls = 0

    def ask(self, prompt: str) -> str:
        key = hashlib.sha256(prompt.encode()).hexdigest()
        if key in self.data:
            return self.data[key]
        last: Exception | None = None
        for attempt in range(self.retries):
            try:
                answer = self.llm(prompt)
                break
            except Exception as exc:  # noqa: BLE001 - the shared engine drops under load
                last = exc
                time.sleep(2 * (attempt + 1))
        else:
            raise RuntimeError(f"the engine did not answer: {last}")
        self.calls += 1
        self.data[key] = answer
        self.path.write_text(json.dumps(self.data, ensure_ascii=False))
        return answer


def http_llm(url: str, model: str, timeout: float = 600.0) -> LLM:
    def ask(prompt: str) -> str:
        body = json.dumps(
            {"model": model, "messages": [{"role": "user", "content": prompt}]}
        ).encode()
        request = urllib.request.Request(
            f"{url.rstrip('/')}/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode())
        return str(data["choices"][0]["message"]["content"] or "")

    return ask


# -- the stages ---------------------------------------------------------------------------------


def write_notes(cache: Cache, sections: list[dict[str, str]]) -> tuple[list[str], str]:
    notes = []
    for number, section in enumerate(sections, start=1):
        notes.append(
            cache.ask(
                "Write short notes (at most 120 words) on this part of a book, in the "
                "language of the text: what happens, who is in it, and the facts a reader "
                "would need later. Notes only, no preamble.\n\n"
                f"PART {number}: {section['title']}\n\n{section['text']}"
            ).strip()
        )
    joined = "\n\n".join(f"[{i}] {n}" for i, n in enumerate(notes, start=1))
    overview = cache.ask(
        "Here are the notes of every part of a book, in order. Write a summary of the whole "
        "work (at most 250 words, in the language of the notes): the arc, the main people and "
        "how things change from beginning to end.\n\n" + joined
    ).strip()
    return notes, overview


def write_questions(
    cache: Cache, sections: list[dict[str, str]], detail: int, whole: int, seed: int
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    questions: list[dict[str, Any]] = []
    pool = list(range(len(sections)))
    for index in rng.sample(pool, min(detail, len(pool))):
        reply = parse_json(
            cache.ask(
                "Write ONE question about a specific fact in this part of a book, one that "
                "cannot be answered without having read it, and its short correct answer. "
                'Reply with JSON only: {"question": "...", "answer": "..."}\n\n'
                f"{sections[index]['text']}"
            )
        )
        if isinstance(reply, dict) and reply.get("question") and reply.get("answer"):
            questions.append({"kind": "detail", "sections": [index], **_qa(reply)})
    far = [(a, b) for a in pool for b in pool if b - a >= max(2, len(pool) // 3)]
    for a, b in rng.sample(far, min(whole, len(far))):
        reply = parse_json(
            cache.ask(
                "Here are two distant parts of the same book. Write ONE question whose "
                "answer needs BOTH of them (how something changed, a link between them), and "
                "its short correct answer. Reply with JSON only: "
                '{"question": "...", "answer": "..."}\n\n'
                f"FIRST PART:\n{sections[a]['text']}\n\nSECOND PART:\n{sections[b]['text']}"
            )
        )
        if isinstance(reply, dict) and reply.get("question") and reply.get("answer"):
            questions.append({"kind": "whole", "sections": [a, b], **_qa(reply)})
    return questions


def _qa(reply: dict[str, Any]) -> dict[str, str]:
    return {"question": str(reply["question"]), "gold": str(reply["answer"])}


def context_for(
    condition: str,
    question: dict[str, Any],
    sections: list[dict[str, str]],
    notes: list[str],
    overview: str,
) -> str:
    if condition == "none":
        return ""
    block = "SUMMARY OF THE WHOLE BOOK:\n" + overview + "\n\nNOTES BY PART:\n"
    block += "\n".join(f"[{i}] {n}" for i, n in enumerate(notes, start=1))
    if condition == "notes+section":
        block += "\n\nTHE ORIGINAL TEXT OF THE PART(S) THE QUESTION IS ABOUT:\n"
        block += "\n\n".join(sections[i]["text"] for i in question["sections"])
    return block + "\n\n"


def answer_and_judge(
    cache: Cache,
    questions: list[dict[str, Any]],
    sections: list[dict[str, str]],
    notes: list[str],
    overview: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for question in questions:
        for condition in CONDITIONS:
            context = context_for(condition, question, sections, notes, overview)
            answer = cache.ask(
                context
                + "Answer briefly, in the language of the question. If you do not know, "
                "say so.\n\nQUESTION: " + question["question"]
            ).strip()
            verdict = parse_json(
                cache.ask(
                    "Does the ANSWER say what the CORRECT ANSWER says (same facts, wording "
                    'may differ)? Reply with JSON only: {"correct": true or false}\n\n'
                    f"QUESTION: {question['question']}\nCORRECT ANSWER: {question['gold']}\n"
                    f"ANSWER: {answer[:1500]}"
                )
            )
            rows.append(
                {
                    "kind": question["kind"],
                    "condition": condition,
                    "correct": bool(
                        isinstance(verdict, dict) and verdict.get("correct")
                    ),
                    "context_chars": len(context),
                }
            )
    return rows


def report(rows: list[dict[str, Any]], questions: int) -> str:
    lines = [f"{questions} questions, answered under {len(CONDITIONS)} conditions", ""]
    for kind in ("detail", "whole", "all"):
        lines.append(f"[{kind}]")
        for condition in CONDITIONS:
            picked = [
                r
                for r in rows
                if r["condition"] == condition and kind in ("all", r["kind"])
            ]
            hits = sum(r["correct"] for r in picked)
            low, high = wilson(hits, len(picked))
            chars = max((r["context_chars"] for r in picked), default=0)
            lines.append(
                f"  {condition:<14} {hits}/{len(picked)} correct "
                f"(95% interval {low:.0%}-{high:.0%}), context up to {chars} chars"
            )
        lines.append("")
    lines.append(
        "Read it with the interval, not the point: with a handful of questions the intervals "
        "overlap and nothing is shown. Notes help only if 'notes' beats 'none' on the "
        "whole-work questions with an interval clear of it."
    )
    return "\n".join(lines)


def run(args: argparse.Namespace, llm: LLM | None = None) -> int:
    text, documents = load_text(Path(args.document), Path(args.skill_dir))
    sections, how = split(text, documents, args.section_chars)
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    detail, whole = args.detail, args.whole
    calls = len(sections) + 1 + detail + whole + (detail + whole) * len(CONDITIONS) * 2
    print(
        f"{len(text)} characters, {len(sections)} sections by {how} "
        f"(largest {max(len(s['text']) for s in sections)}), "
        f"{calls} LLM calls, about {calls * SECONDS_PER_CALL // 60} minutes"
    )
    if args.plan:
        return 0
    cache = Cache(out / "cache.json", llm or http_llm(args.llm_url, args.model))
    notes, overview = write_notes(cache, sections)
    questions = write_questions(cache, sections, detail, whole, args.seed)
    rows = answer_and_judge(cache, questions, sections, notes, overview)
    summary = report(rows, len(questions))
    (out / "report.txt").write_text(summary)
    (out / "notes.json").write_text(
        json.dumps({"overview": overview, "notes": notes}, ensure_ascii=False, indent=1)
    )
    print(summary)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "document", help="a .txt/.md file, or anything the document skill reads"
    )
    parser.add_argument("--out", required=True)
    parser.add_argument("--skill-dir", default=str(DEFAULT_SKILL_DIR))
    parser.add_argument("--section-chars", type=int, default=8000)
    parser.add_argument(
        "--detail", type=int, default=8, help="questions about one section"
    )
    parser.add_argument(
        "--whole", type=int, default=6, help="questions needing two sections"
    )
    parser.add_argument("--seed", type=int, default=3)
    parser.add_argument("--llm-url", default="http://127.0.0.1:14848/v1")
    parser.add_argument("--model", default="gemini")
    parser.add_argument("--plan", action="store_true", help="count the calls and stop")
    return run(parser.parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
