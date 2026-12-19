"""What an agent task is doing right now, for the Agent panel.

The ``agent_tasks`` row only says ``running``; it cannot say whether the loop is waiting for the
model, thinking, running a tool or whether the process that ran it is gone. The loop reports its
phase here (in memory, one small entry per task) and the panel reads it.

An entry remembers the asyncio task that wrote it. When that task is finished, cancelled or the
process restarted, the entry is no longer *live*: a ``running`` row with no live entry is shown as
stalled instead of as work in progress, which is the truth when the loop died without finalising
the row. Nothing here reads message text: the phase is an enum and the detail is the tool name.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

#: The phases a loop reports.
WAITING = "waiting"  # queued for the model behind people's messages
THINKING = "thinking"  # a model call is in flight
TOOL = "tool"  # a tool / action is executing

_MAX_ENTRIES = 200
_DETAIL_CHARS = 240


@dataclass
class _Entry:
    phase: str
    detail: str
    iteration: int | None
    max_iterations: int | None
    since: float
    owner: asyncio.Task[Any] | None
    first_seen: float = field(default_factory=time.time)


_entries: dict[int, _Entry] = {}


def _current_task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _prune() -> None:
    """Drop entries whose loop is over, and the oldest ones beyond the bound."""
    for task_id in [
        k for k, v in _entries.items() if v.owner is not None and v.owner.done()
    ]:
        _entries.pop(task_id, None)
    if len(_entries) > _MAX_ENTRIES:
        for task_id, _ in sorted(_entries.items(), key=lambda kv: kv[1].since)[
            : len(_entries) - _MAX_ENTRIES
        ]:
            _entries.pop(task_id, None)


def set_phase(
    task_id: int | None,
    phase: str,
    detail: str = "",
    *,
    iteration: int | None = None,
    max_iterations: int | None = None,
) -> None:
    """Record what the loop of ``task_id`` is doing now. Never raises."""
    if task_id is None:
        return
    try:
        previous = _entries.get(int(task_id))
        _entries[int(task_id)] = _Entry(
            phase=phase,
            detail=str(detail or "")[:_DETAIL_CHARS],
            iteration=iteration
            if iteration is not None
            else (previous.iteration if previous else None),
            max_iterations=(
                max_iterations
                if max_iterations is not None
                else (previous.max_iterations if previous else None)
            ),
            since=time.time(),
            owner=_current_task(),
            first_seen=previous.first_seen if previous else time.time(),
        )
        _prune()
    except Exception:
        return


def get_activity(task_id: int | None) -> dict[str, Any] | None:
    """The live activity of a task, or ``None`` when no loop is running it."""
    if task_id is None:
        return None
    entry = _entries.get(int(task_id))
    if entry is None or entry.owner is None or entry.owner.done():
        return None
    now = time.time()
    return {
        "phase": entry.phase,
        "detail": entry.detail,
        "iteration": entry.iteration,
        "max_iterations": entry.max_iterations,
        "phase_seconds": max(0.0, round(now - entry.since, 1)),
        "running_seconds": max(0.0, round(now - entry.first_seen, 1)),
    }
