"""T6 typed caretaker task stepper (Synth side, local only).

A bounded state machine over the REAL LittleFarmConnector typed-action adapter.
It never parses natural language, never calls a provider/model, never imports
the core initializer, and never grants policy authority (the game owns budgets
and permission). Caller supplies a bounded list of existing typed mutation
actions; this module only sequences them through ``connector.act`` and reads
the real VesselActionResult contract.

Invariants: stable per-step intent identity; at most one step awaiting terminal;
pending/unknown is NOT success; advance only on committed; exact
intent/scope reconciliation via ``command_status`` before any new work; same
task id with a changed normalized plan is a conflict; local cancel and
conversation preemption suppress future steps without pretending a remote
rollback; memory and plan length are bounded.
"""
from __future__ import annotations

import asyncio
import math
import uuid
from collections import deque
from typing import Any, Dict, List, Optional, Tuple

from .protocol import TERMINAL_STATUSES, fingerprint, is_identifier

#: Only the four existing, game-authoritative mutation verbs are legal steps.
MUTATION_VERBS: Tuple[str, ...] = ("plant", "harvest", "buy_seed", "sell")
MIN_STEPS = 1
MAX_STEPS = 64
MAX_IDENTIFIER = 128
MAX_HISTORY = 16
_SAFE_INT_LIMIT = 9007199254740992
_TERMINAL_FAIL = frozenset({"refused", "cancelled"})
_ENVELOPE_KEYS = ("intent_id", "session_id", "world_epoch", "attempt_id", "status")
# Exact local-refusal details emitted by the real adapter BEFORE any send.
_KNOWN_LOCAL_REFUSALS = frozenset({
    "not_connected",
    "command_status requires intent_id",
    # Exact pre-send validation refusals from the real adapter.
    "invalid_buy_seed_args", "invalid_sell_args", "invalid_catalog_args",
})
_KNOWN_LOCAL_REFUSAL_PREFIXES = ("mutation_busy:", "unsupported_action:")


def _safe_int(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= _SAFE_INT_LIMIT
    if isinstance(value, float):
        return math.isfinite(value) and value == math.floor(value) and abs(value) <= float(_SAFE_INT_LIMIT)
    return False


def _safe_num(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (ValueError, OverflowError):
        return False


def _bounded_str(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_IDENTIFIER


def _validate_step(verb: str, args: Any) -> Optional[Dict[str, Any]]:
    """Normalize one typed step; refuse unknown keys, bools, fractions, NaN."""
    if not isinstance(args, dict):
        return None
    if verb in ("buy_seed", "sell"):
        id_field = "crop_id" if verb == "buy_seed" else "item_id"
        if set(args) - {id_field, "count"} or id_field not in args or "count" not in args:
            return None
        if (not _bounded_str(args[id_field]) or not is_identifier(args[id_field])
                or not _safe_int(args["count"])):
            return None
        count = int(args["count"])
        if not (1 <= count <= 1000):
            return None
        return {id_field: args[id_field], "count": count}
    if verb == "plant":
        if set(args) - {"crop_id", "x", "z"} or not {"crop_id", "x", "z"}.issubset(args):
            return None
        if not _bounded_str(args["crop_id"]):
            return None
        if not (_safe_num(args["x"]) and _safe_num(args["z"])):
            return None
        return {"crop_id": args["crop_id"], "x": args["x"], "z": args["z"]}
    if verb == "harvest":
        if set(args) - {"kind", "id", "cell"} or "kind" not in args:
            return None
        kind = args["kind"]
        if kind == "plant":
            # Native contract: positive numeric id; integral JSON float normalizes
            # to int. Strings, bools, fractions and non-positive values are not
            # repaired or looked up by name.
            if "cell" in args or not _safe_int(args.get("id")) or int(args["id"]) <= 0:
                return None
            return {"kind": "plant", "id": int(args["id"])}
        if kind == "grid_crop":
            if "id" in args:
                return None
            cell = args.get("cell")
            if not isinstance(cell, list) or len(cell) != 2 or not all(_safe_int(v) for v in cell):
                return None
            return {"kind": "grid_crop", "cell": [int(v) for v in cell]}
        return None
    return None


def _bridge_of(result: Any) -> Dict[str, Any]:
    data = getattr(result, "data", None)
    if isinstance(data, dict):
        bridge = data.get("bridge")
        if isinstance(bridge, dict):
            return bridge
    return {}


def _known_local_refusal(result: Any, bridge: Dict[str, Any]) -> Optional[str]:
    """Only an exact real-adapter pre-send refusal is provably unsent.

    Every other result without a bridge stays in the transport-uncertainty
    path; it is never declared committed, cancelled, or locally refused.
    """
    if bool(getattr(result, "ok", False)) or bridge:
        return None
    detail = getattr(result, "detail", None)
    if not isinstance(detail, str):
        return None
    if detail in _KNOWN_LOCAL_REFUSALS or detail.startswith(_KNOWN_LOCAL_REFUSAL_PREFIXES):
        return detail
    return None


class CaretakerTaskStepper:
    """Connector-bound, bounded typed task stepper. One task at a time."""

    def __init__(self, connector: Any) -> None:
        self._connector = connector
        self._task: Optional[Dict[str, Any]] = None
        self._history: deque = deque(maxlen=MAX_HISTORY)
        # Single-flight gate and lifecycle generation: one advance at a time,
        # and every await revalidates both before any new mutation.
        self._lock = asyncio.Lock()
        self._generation = 0

    # -- introspection -------------------------------------------------
    def has_task(self) -> bool:
        return self._task is not None

    def history(self) -> List[Dict[str, Any]]:
        return [dict(h) for h in self._history]

    def _record(self, outcome: str) -> None:
        t = self._task
        self._history.append({
            "outcome": str(outcome),
            "task_id": t["task_id"] if t else None,
            "index": t["index"] if t else -1,
            "state": t["state"] if t else "idle",
            "generation": t.get("generation") if t else -1,
        })

    def status_metadata(self) -> Dict[str, Any]:
        """Sanitized additive observation metadata: no tokens/private ids."""
        t = self._task
        if t is None:
            return {"active": False, "state": "idle", "remaining_steps": 0,
                    "preempted": False, "rolled_back": False}
        return {
            "active": True,
            "task_id": t["task_id"],
            "state": t["state"],
            "index": t["index"],
            "total_steps": len(t["steps"]),
            "remaining_steps": len(t["steps"]) - t["index"],
            "pending_intent_id": t["pending"],
            "outcome": t["outcome"],
            "preempted": t["state"] == "preempted",
            "rolled_back": False,
            "last_bridge_status": t["last_bridge"].get("status"),
        }

    def status(self, detail: Optional[str] = None, advanced: bool = False) -> Dict[str, Any]:
        t = self._task
        out = self.status_metadata()
        out["advanced"] = bool(advanced)
        out["detail"] = detail or out.get("state", "idle")
        out["ok"] = t is not None and self._task["state"] in ("ready", "pending", "done")
        return out

    def _refuse(self, detail: str) -> Dict[str, Any]:
        out = {
            "ok": False,
            "detail": detail,
            "state": self._task["state"] if self._task else "idle",
            "active": self._task is not None,
            "advanced": False,
        }
        return out

    def _sanitize_bridge(self, bridge: Dict[str, Any]) -> Dict[str, Any]:
        return {k: bridge.get(k) for k in _ENVELOPE_KEYS}

    # -- plan normalization -------------------------------------------
    def _normalize_plan(self, task_id: Any, steps: Any):
        if not _bounded_str(task_id) or not is_identifier(task_id):
            return "invalid_task_id"
        if not isinstance(steps, list) or not (MIN_STEPS <= len(steps) <= MAX_STEPS):
            return "invalid_step_count"
        cleaned: List[Tuple[str, Dict[str, Any]]] = []
        for step in steps:
            if not isinstance(step, dict) or set(step) - {"verb", "args"}:
                return "invalid_step"
            verb = step.get("verb")
            if verb not in MUTATION_VERBS:
                return "invalid_verb"
            args = _validate_step(verb, step.get("args"))
            if args is None:
                return "invalid_args"
            cleaned.append((verb, args))
        try:
            plan_fp = fingerprint("caretaker_plan", {
                "task_id": task_id,
                "steps": [{"verb": v, "args": a} for v, a in cleaned],
            })
        except Exception:
            return "invalid_plan"
        return (plan_fp, cleaned)

    # -- lifecycle -----------------------------------------------------
    def create(self, task_id: Any, steps: Any) -> Dict[str, Any]:
        """Install one bounded task; same id + same plan is idempotent."""
        plan = self._normalize_plan(task_id, steps)
        if isinstance(plan, str):
            return self._refuse(plan)
        plan_fp, cleaned = plan
        if self._task is not None:
            if self._task["task_id"] != task_id:
                return self._refuse("task_busy")
            if self._task["plan_fp"] != plan_fp:
                self._record("plan_conflict")
                return self._refuse("plan_conflict")
            return self.status(detail="idempotent_replay")
        task = {
            "task_id": task_id,
            "plan_fp": plan_fp,
            "steps": [
                {"verb": v, "args": a, "intent_id": uuid.uuid4().hex}
                for v, a in cleaned
            ],
            "index": 0,
            "state": "ready",
            "pending": None,
            "pending_scope": {},
            "last_bridge": {},
            "outcome": "created",
        }
        self._generation += 1
        task["generation"] = self._generation
        self._task = task
        self._record("created")
        return self.status(detail="created")

    def cancel(self, reason: str = "local_cancel") -> Dict[str, Any]:
        """Suppress future steps; never claims a remote rollback."""
        if self._task is None:
            return self._refuse("no_task")
        if self._task["state"] in ("done", "stopped", "conflict", "preempted"):
            return self.status(detail="already_terminal")
        self._generation += 1
        self._task["state"] = "stopped"
        self._task["pending"] = None
        self._task["outcome"] = "cancelled"
        self._record("cancelled:" + str(reason))
        return self.status(detail="cancelled")

    def preempt(self, reason: str = "conversation_preemption") -> Dict[str, Any]:
        """Conversation preemption: no future step, committed truth preserved."""
        if self._task is None:
            return self._refuse("no_task")
        if self._task["state"] in ("done", "stopped", "conflict", "preempted"):
            return self.status(detail="already_terminal")
        self._generation += 1
        self._task["state"] = "preempted"
        self._task["pending"] = None
        self._task["outcome"] = "preempted"
        self._record("preempted:" + str(reason))
        return self.status(detail="preempted")

    def clear(self) -> Dict[str, Any]:
        """Explicit bounded-memory cleanup. No remote effect."""
        self._generation += 1
        self._task = None
        self._record("cleared")
        return {"ok": True, "detail": "cleared", "active": False, "advanced": False}

    # -- sequential terminal gating -----------------------------------
    # -- concurrency: single flight + post-await lifecycle revalidation --
    def _still_current(self, t: Dict[str, Any], gen: int) -> bool:
        """True only if the awaited work still belongs to the live task epoch."""
        return (
            self._task is t
            and self._generation == gen
            and t.get("generation") == gen
            and t["state"] in ("ready", "pending")
        )

    def _record_late(self, t, step, result, gen, where) -> None:
        """Record the honest late terminal truth without resurrecting the task."""
        bridge = _bridge_of(result)
        self._history.append({
            "outcome": where,
            "late_status": bridge.get("status"),
            "late_intent_id": step["intent_id"],
            "task_id": t["task_id"],
            "generation": gen,
            "index": t["index"],
            "state": t["state"],
            "suppressed": True,
        })

    def _current_status(self, detail: str) -> Dict[str, Any]:
        out = self.status(detail=detail)
        out["suppressed_late_outcome"] = True
        return out

    async def advance(self) -> Dict[str, Any]:
        """Serialize ticks: no two advances may dispatch the same logical step."""
        async with self._lock:
            return await self._advance_locked()

    async def _advance_locked(self) -> Dict[str, Any]:
        t = self._task
        if t is None:
            return self._refuse("no_task")
        if t["state"] in ("done", "stopped", "conflict", "preempted"):
            return self.status(detail="terminal_no_work")
        if t["pending"] is not None:
            return await self._reconcile(t, t["generation"])
        if t["index"] >= len(t["steps"]):
            t["state"] = "done"
            t["outcome"] = "done"
            self._record("done")
            return self.status(detail="done")
        return await self._dispatch(t, t["generation"])

    async def _dispatch(self, t: Dict[str, Any], gen: int) -> Dict[str, Any]:
        if not self._still_current(t, gen):
            return self._current_status("suppressed_before_dispatch")
        step = t["steps"][t["index"]]
        args = dict(step["args"])
        args["intent_id"] = step["intent_id"]
        result = await self._connector.act(step["verb"], args)
        if not self._still_current(t, gen):
            self._record_late(t, step, result, gen, "late_terminal_suppressed")
            return self._current_status("late_terminal_suppressed")
        bridge = _bridge_of(result)
        unsent = _known_local_refusal(result, bridge)
        if unsent is not None:
            # No frame left this process: there is no remote intent to track.
            t["state"] = "stopped"
            t["pending"] = None
            t["pending_scope"] = {}
            t["last_bridge"] = {}
            t["outcome"] = "local_unsent"
            self._record("local_unsent:" + unsent)
            return self.status(detail="local_unsent:" + unsent)
        t["last_bridge"] = self._sanitize_bridge(bridge)
        status = bridge.get("status")
        if status == "committed" and getattr(result, "ok", False) is True:
            return self._commit(t, "committed")
        if status in _TERMINAL_FAIL:
            t["state"] = "stopped"
            t["pending"] = None
            t["outcome"] = status
            self._record("stopped:" + str(status))
            return self.status(detail="terminal_" + str(status))
        t["pending"] = step["intent_id"]
        t["pending_scope"] = {
            "session_id": bridge.get("session_id"),
            "world_epoch": bridge.get("world_epoch"),
        }
        t["state"] = "pending"
        t["outcome"] = status or "unknown"
        self._record("pending:" + str(status))
        return self.status(detail="pending")

    def _commit(self, t: Dict[str, Any], detail: str) -> Dict[str, Any]:
        t["index"] += 1
        t["pending"] = None
        t["pending_scope"] = {}
        t["outcome"] = "committed"
        t["state"] = "done" if t["index"] >= len(t["steps"]) else "ready"
        self._record("committed:" + str(t["index"]))
        return self.status(detail=detail, advanced=True)

    async def _reconcile(self, t: Dict[str, Any], gen: int) -> Dict[str, Any]:
        target = t["pending"]
        query = await self._connector.act("command_status", {"intent_id": target})
        if not self._still_current(t, gen):
            self._record_late(t, t["steps"][t["index"]], query, gen, "late_reconcile_suppressed")
            return self._current_status("late_reconcile_suppressed")
        qb = _bridge_of(query)
        data = query.data if isinstance(getattr(query, "data", None), dict) else {}
        settled = (
            getattr(query, "ok", False) is True
            and qb.get("status") == "committed"
            and data.get("known") is True
            and data.get("settled") is True
            and data.get("intent_id") == target
            and data.get("status") in TERMINAL_STATUSES
        )
        if settled:
            for key in ("session_id", "world_epoch"):
                expected = (t.get("pending_scope") or {}).get(key)
                if expected is not None and qb.get(key) is not None and qb.get(key) != expected:
                    settled = False
                    break
        t["last_bridge"] = self._sanitize_bridge(qb)
        if not settled:
            t["outcome"] = "unknown"
            self._record("reconcile_pending")
            return self.status(detail="reconcile_pending")
        report = data.get("status")
        if report == "committed":
            out = self._commit(t, "reconciled_committed")
            if t["state"] == "ready" and t["index"] < len(t["steps"]):
                return await self._dispatch(t, gen)
            return out
        t["state"] = "stopped"
        t["pending"] = None
        t["outcome"] = report
        self._record("stopped:" + str(report))
        return self.status(detail="terminal_" + str(report))


STEPPER_CLASS = CaretakerTaskStepper
