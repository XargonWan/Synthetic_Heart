"""Per-turn prompt blocks an extension contributes (capability ``prompt.contribute``).

The older plugin hook ``get_static_injection`` returned a dict merged into the prompt's
context section.  An extension cannot write into that dict directly, so the Core calls
``prompt.contribute`` on every connected extension that declared and was granted the
capability, with a :func:`core.extensions.turn_info.turn_snapshot` of the turn:

    ``{"turn": {...}}`` -> ``[{"slot": "scene" | "current_turn", ...}, ...]``

* ``scene``: one text block placed in the prompt's ``context_note`` slot, rendered in the
  current-turn Reality Anchor (not the system context, whose prefix must stay stable).  The
  extension itself decides eligibility from ``turn``.
* ``current_turn``: the block is held back from the system context and rendered in the
  current user turn only, and only when the Core verifies the turn is a private chat
  with the interface owner (``turn.owner`` mirrors that check, but the renderer gates
  again, fail closed).  Requires ``label`` (1-80 chars, one line) and optional ``end``
  (the closing marker, default ``"extension contribution"``).

The turn snapshot carries message ``text`` and debrief ``replies`` only when the
extension's manifest asks for them with ``[permissions] reads_text = true``; the
capability is sensitive and should be granted deliberately.

Callers fail soft: a slow, silent or failing extension contributes nothing and never
blocks the prompt.  The whole call is bounded (``CALL_TIMEOUT``).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Any

CAP_PROMPT = "prompt.contribute"
#: Prompt assembly is on the turn's critical path.
CALL_TIMEOUT = 2.0
MAX_BLOCKS = 4
MAX_TEXT = 4000
#: Prompt-section key carrying the context note to the current-turn anchor renderer.
CONTEXT_NOTE_KEY = "context_note"
#: Context-section key carrying current-turn blocks to the renderer.  Consumed by
#: ``core.prompt_engine._render_current_turn_plugin_blocks``.
EXTENSION_CURRENT_TURN_KEY = "_extension_current_turn"

_LABEL_JUNK = re.compile(r"[\[\]\r\n]+")
_END_MARKER = re.compile(r"\[(\s*/?\s*end\b[^\]]*)\]", re.IGNORECASE)


def _clean_label(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = _LABEL_JUNK.sub(" ", value).strip()
    return text[:limit]


def _clean_text(value: str) -> str:
    """Neutralise a closing marker the block text could forge."""
    return _END_MARKER.sub(
        lambda match: "(" + match.group(0)[1:-1].strip() + ")", value
    )


def normalize_blocks(raw: Any) -> list[dict[str, Any]]:
    """Validate the extension's reply, dropping anything malformed or oversized."""
    if not isinstance(raw, list):
        return []
    blocks: list[dict[str, Any]] = []
    for item in raw[:MAX_BLOCKS]:
        if not isinstance(item, Mapping):
            continue
        slot = str(item.get("slot", "")).strip().lower()
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        text = text.strip()[:MAX_TEXT]
        if slot == "scene":
            blocks.append({"slot": "scene", "text": _clean_text(text)})
        elif slot in {"current_turn", "current"}:
            label = _clean_label(item.get("label"), 80)
            if not label:
                continue
            end = _clean_label(item.get("end"), 40) or "extension contribution"
            blocks.append(
                {
                    "slot": "current_turn",
                    "label": label,
                    "end": end,
                    "text": _clean_text(text),
                }
            )
    return blocks


async def _ask(session: Any, message: Any, context_memory: Any) -> list[dict[str, Any]]:
    if getattr(session.peer, "closed", False):
        return []
    try:
        from core.extensions.turn_info import session_reads_text, turn_snapshot

        snapshot = turn_snapshot(
            message,
            context_memory,
            include_text=session_reads_text(session),
        )
    except Exception:
        return []
    if not snapshot.get("interface_path"):
        return []
    try:
        result = await session.call(
            CAP_PROMPT, {"turn": snapshot}, timeout=CALL_TIMEOUT
        )
    except Exception:  # noqa: BLE001 - a silent or failing extension contributes nothing
        return []
    return normalize_blocks(result)


def merge_prompt_blocks(target: dict[str, Any], blocks: Mapping[str, Any]) -> None:
    """Merge extension prompt blocks into ``target`` without replacing a context note."""
    for key, value in blocks.items():
        if key == CONTEXT_NOTE_KEY and isinstance(value, str):
            existing = target.get(key)
            if isinstance(existing, str) and existing.strip():
                target[key] = (existing.rstrip() + "\n" + value.strip())[: MAX_TEXT * 2]
            else:
                target[key] = value
        else:
            target[key] = value


async def collect_prompt_blocks(
    message: Any, context_memory: Any = None
) -> dict[str, Any]:
    """Ask every extension that can contribute for its blocks of this turn.

    Returns the dict to merge into the prompt's context section: an optional
    ``context_note`` string and an optional ``_extension_current_turn`` list.
    """
    try:
        from core.extensions.runtime import get_extension_runtime
        from core.extensions.turn_info import turn_snapshot

        probe = turn_snapshot(message, context_memory, include_text=False)
    except Exception:
        return {}
    if not probe.get("interface_path"):
        return {}
    if probe.get("beat") or probe.get("beat_type") or probe.get("internal"):
        return {}
    runtime = get_extension_runtime()
    if runtime is None:
        return {}
    sessions = [
        session
        for session in runtime.gateway.sessions.values()
        if session.allowed(CAP_PROMPT)
    ]
    if not sessions:
        return {}
    results = await asyncio.gather(
        *(_ask(session, message, context_memory) for session in sessions),
        return_exceptions=True,
    )
    injections: dict[str, Any] = {}
    current: list[dict[str, Any]] = []
    for result in results:
        if isinstance(result, Exception) or not isinstance(result, list):
            continue
        for block in result:
            if block["slot"] == "scene":
                existing = injections.get(CONTEXT_NOTE_KEY)
                text = block["text"]
                if isinstance(existing, str) and existing:
                    injections[CONTEXT_NOTE_KEY] = (existing + "\n" + text)[
                        : MAX_TEXT * 2
                    ]
                else:
                    injections[CONTEXT_NOTE_KEY] = text
            elif len(current) < MAX_BLOCKS:
                current.append(
                    {
                        "label": block["label"],
                        "end": block["end"],
                        "text": block["text"],
                    }
                )
    if current:
        injections[EXTENSION_CURRENT_TURN_KEY] = current
    return injections
