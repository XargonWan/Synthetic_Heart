"""A Rift Vessel connector, written as an extension (``[[provides.vessels]]``).

A connector is the synth's body in one world. The Vessel in the Core decides *what* to do and
remembers it; the connector connects to the game or room, reports what happens, and does what
it is asked. Subclass :class:`VesselConnector` and give it to ``ctx.vessels.serve(name,
connector)``.

The method names are the ones the Core's connector contract uses, so a connector written for
the Core moves here almost unchanged. Two groups:

* **Coroutines the Core awaits**: ``connect``, ``disconnect``, ``act``, ``motor_step``, ``passive_step``, the
  goal and quest lookups, ``inspect``, ``subject_terms``, ``get_world_state``, ``get_embodiment_assets``.
* **Plain answers the Core reads without waiting**: ``is_connected``, ``idle_busy``,
  ``describe_surroundings``, ``get_world_actions`` and the like. The Core cannot wait for
  those, so :meth:`snapshot` collects them and the SDK pushes the snapshot to the Core
  whenever it changes (checked after every call and every second while connected).
  Call :meth:`VesselConnector.changed` to push at once.

Standard library only: it never imports ``core``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

#: ``await emit({"event_type": ..., "summary": ...})`` reports something that happened.
Emit = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass
class ActionResult:
    """What carrying out an action came to. Never raise for an ordinary in-world failure:
    return ``ok=False`` with a ``detail``."""

    ok: bool
    detail: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


class VesselConnector:
    """Base class of a connector. Override what your world supports."""

    #: The world's chat is still there on the next visit (declare it in the manifest too).
    remembers_chat: bool = False
    #: Why the last ``connect`` failed (shown to the person who asked to enter the world).
    last_error: str | None = None
    #: She is a person in a room, not a bot with goals: when nobody talks to her she is told
    #: what is around her and asked what she wants to do (the Vessel's idle beat).
    uses_idle_beat: bool = False
    #: The Core verbs (``say``, ``move``, ``look``...) this world offers; ``None``: all of them.
    core_verbs: frozenset[str] | set[str] | list[str] | None = None
    #: The text to show for a Core verb in this world, in place of the generic one.
    core_verb_descriptions: dict[str, str] = {}

    def __init__(self) -> None:
        self._changed: Callable[[], None] | None = None
        self._deliberate_in_flight = 0
        #: Set by the SDK before ``connect`` runs: reports an event to the Vessel.
        self._emit: Emit | None = None

    async def _explore_deliver(self, event: dict[str, Any]) -> bool:
        """The hand-over a walk (:mod:`synth_sdk.exploration`) uses to tell how it ended."""
        if self._emit is None:
            return False
        return bool(await self._emit(event))

    # ------------------------------------------------------------- lifecycle

    async def connect(self, settings: dict[str, Any], emit: Emit) -> bool:
        """Connect to the world and start reporting events with ``emit``. On failure
        return ``False`` and set :attr:`last_error`."""
        raise NotImplementedError

    async def disconnect(self) -> None:
        """Leave the world and release what you hold. Safe to call twice."""

    async def act(
        self, action: str, payload: dict[str, Any]
    ) -> ActionResult | dict[str, Any]:
        """Carry out a normalised action (``say``, ``move``, ``look``, ...)."""
        raise NotImplementedError

    @property
    def deliberate_action_in_flight(self) -> bool:
        """True while a cognition-driven action runs: a fast reflex layer must yield."""
        return self._deliberate_in_flight > 0

    async def act_deliberate(
        self, action: str, payload: dict[str, Any]
    ) -> ActionResult | dict[str, Any]:
        """An action the model chose: keeps :attr:`deliberate_action_in_flight` set."""
        self._deliberate_in_flight += 1
        try:
            return await self.act(action, payload)
        finally:
            self._deliberate_in_flight -= 1

    # ------------------------------------------------------- awaited by the Core

    async def get_embodiment_assets(
        self, wanted_animations: list[str] | None = None
    ) -> dict[str, Any] | None:
        return None

    async def get_world_state(self) -> dict[str, Any] | None:
        """``{"environment", "health", "position", "possible_actions", "flags", "extra"}``."""
        return None

    async def idle_intention(self) -> dict[str, Any] | None:
        return None

    async def motor_step(self, goal: dict[str, Any] | None) -> dict[str, Any]:
        return {"acted": False, "reason": "no_motorics"}

    async def passive_step(self, lease: dict[str, Any]) -> dict[str, Any]:
        """One low-risk step so the body stays alive while the synth's attention is elsewhere.

        Asked only right after ``motor_step`` answered with reason ``no_goal`` or ``no_motor_step``
        (the body is free), when the Vessel's passive activity is on and nobody is talking to her.
        ``lease`` is ``{"tick", "max_ticks", "expired"}``: keep working the same selection while
        ``expired`` is false; when it is true let it go and do not re-pick the same one at once.
        Decide from structure, never from a goal's text; no prompt, no turn. Answer
        ``{"acted": True, "action": ..., "reason": "passive_activity"}`` or ``{"acted": False, ...}``.
        Yield on your own if the body became busy or unsafe since the motor step. Optional."""
        return {"acted": False, "reason": "no_passive_activity"}

    async def subject_terms(self, subject: dict[str, Any]) -> list[str]:
        """The titles to search for ``subject`` (``{"name", "kind", "id", "origin"}``) when its
        name is not one: how your world spells a thing in its wiki. Optional."""
        return []

    async def inspect(self, subject: dict[str, Any]) -> dict[str, Any] | None:
        """What the game itself says about ``subject`` right now (``{"title", "text"}``), or
        ``None``. Used when the world card lists a ``world`` source: real values, and the only
        source for what no wiki knows (a mod). Optional."""
        return None

    async def evaluate_goal_completion(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        return {"satisfied": False}

    async def evaluate_goal_completion_from_history(
        self, *args: Any, **kwargs: Any
    ) -> dict[str, Any]:
        return {"satisfied": False}

    async def get_active_goal(self) -> dict[str, Any] | None:
        return None

    async def complete_active_goal(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"status": "noop"}

    async def get_bases(self) -> list[dict[str, Any]]:
        return []

    async def get_active_quest(self) -> dict[str, Any] | None:
        return None

    async def on_entity_killed(self, mob_kind: str) -> None:
        return None

    async def probe_external_liveness(self) -> bool:
        return False

    def set_explore_budget(self, seconds: float) -> None:
        return None

    # ------------------------------------------- answers the Core reads at once

    @property
    def is_connected(self) -> bool:
        return False

    def get_in_world_name(self) -> str | None:
        return None

    def get_world_identity(self) -> str | None:
        return None

    def get_progression_context(self) -> list[str] | None:
        return None

    def get_progression_stage(self) -> dict[str, Any] | None:
        return None

    def describe_surroundings(self) -> str | None:
        return None

    def idle_busy(self) -> bool:
        return False

    def idle_ready_since(self) -> float | None:
        return 0.0

    def idle_journal(self) -> list[tuple[float, str]]:
        return []

    def idle_settled_since(self) -> float:
        """When her body was last done with what it was doing (``time.monotonic()``;
        0.0: not known)."""
        return 0.0

    def idle_act_starts(self) -> list[float]:
        """When each verb she chose began (``time.monotonic()``), newest last: the idle
        beat times its first verb from them."""
        return []

    def body_state(self) -> dict[str, Any] | None:
        """What her body is doing, for the idle beat: ``{"settled": bool, "busy_since":
        monotonic or None, "last_verb": str}``. ``None``: a world that does not say (the
        beat never waits for a body it cannot see)."""
        return None

    def describe_capabilities(self) -> dict[str, Any]:
        return {}

    def get_world_actions(self) -> dict[str, dict[str, Any]]:
        return {}

    def describe_world(self) -> dict[str, Any] | None:
        """The card of your world: what the Vessel consults. ``{"game", "version", "kinds",
        "sources": [{"type": "world" | "notes" | "mediawiki" | "web_search", ...}], "style"}``.
        The Vessel does the consulting (order, cache, distilling, network); you say what the world
        is and where its truth is. See ``docs/plugin_platform/vessel_knowledge_design.rst``."""
        return None

    def snapshot(self) -> dict[str, Any]:
        """What the Core answers without asking you. Override to add or drop keys."""
        return {
            "is_connected": bool(self.is_connected),
            "last_error": self.last_error,
            "in_world_name": self.get_in_world_name(),
            "world_identity": self.get_world_identity(),
            "progression_context": self.get_progression_context(),
            "progression_stage": self.get_progression_stage(),
            "surroundings": self.describe_surroundings(),
            "idle_busy": self.idle_busy(),
            "idle_ready_since": self.idle_ready_since(),
            "idle_journal": [list(item) for item in self.idle_journal()],
            "idle_settled_since": self.idle_settled_since(),
            "idle_act_starts": list(self.idle_act_starts()),
            "body": self.body_state(),
            "capabilities": self.describe_capabilities(),
            "world_actions": self.get_world_actions(),
            "world_card": self.describe_world(),
            "uses_idle_beat": bool(self.uses_idle_beat),
            "core_verbs": None if self.core_verbs is None else sorted(self.core_verbs),
            "core_verb_descriptions": dict(self.core_verb_descriptions),
        }

    def changed(self) -> None:
        """Something the Core reads at once has changed: push the snapshot now."""
        if self._changed is not None:
            self._changed()
