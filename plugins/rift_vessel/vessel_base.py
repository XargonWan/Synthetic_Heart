# plugins/rift_vessel/vessel_base.py
"""Base class and data types for Rift Vessel connectors.

A Vessel connector bridges SyntH to a single game world (Minecraft, Skyrim,
VRChat, ...). It is responsible only for **embodiment** — translating in-world
events into normalized :class:`PerceptionEvent` objects, and translating
SyntH's normalized actions into world-specific commands. Cognition, memory and
identity stay in the SyntH core (see the Rift Vessel decision boundary in
``docs/rift_vessel.rst``).

All connectors must subclass :class:`VesselConnectorBase` and implement the
abstract methods. Register a connector at module import time::

    from core.vessel_registry import register_vessel_connector
    from plugins.rift_vessel.vessel_base import VesselConnectorBase

    class MyWorldConnector(VesselConnectorBase):
        display_name = "My World"
        ...

    CONNECTOR_CLASS = MyWorldConnector
    register_vessel_connector("myworld", __name__, label="My world connector")

Design constraints (per project decisions):

* Connectors **must not** create agentic tasks (no Agent Lane / Drone spawn).
  Vessel actions run on the normal action path.
* Connectors **must not** write diary/memory entries mid-session. The Vessel
  interface buffers experiences and flushes a single autobiographical entry at
  end-of-session (explicit logout or long inactivity cooldown).
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List


@dataclass
class WorldState:
    """A normalized snapshot of the vessel's current environment.

    Kept deliberately technical (not narrative) so the cognition layer retains
    decision fidelity — see the perception discussion in issue #310.

    Attributes:
        environment:      Short world identifier, e.g. ``"minecraft"``.
        health:           Optional current health, engine-defined scale.
        position:         Optional ``{"x", "y", "z"}`` (or world-specific) coords.
        possible_actions: Normalized action names the vessel can currently take
                          (e.g. ``["move", "attack", "use"]``).
        flags:            Free-form technical state flags (combat, daytime, ...).
        extra:            Connector-specific payload, opaque to the core.
    """

    environment: str
    health: float | None = field(default=None)
    position: Dict[str, Any] | None = field(default=None)
    possible_actions: List[str] = field(default_factory=list)
    flags: Dict[str, Any] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PerceptionEvent:
    """A single normalized event perceived from the world.

    The Vessel interface applies lightweight salience filtering (dedup +
    rate-limit) before injecting selected events into the message chain. A
    future perception/salience worker may replace this simple filter without
    changing this contract.

    Attributes:
        environment:  Short world identifier, e.g. ``"minecraft"``.
        event_type:   Normalized type, e.g. ``"chat"``, ``"proximity"``,
                      ``"damage"``, ``"spawn"``.
        summary:      Short human-readable summary of the event.
        actor:        Optional originating actor id/name (player, mob, ...).
        salience:     Optional connector hint in [0.0, 1.0]; higher = more
                      likely to reach cognition. ``None`` = let the interface
                      decide.
        data:         Structured technical payload (vectors, distances, ...).
    """

    environment: str
    event_type: str
    summary: str
    actor: str | None = field(default=None)
    salience: float | None = field(default=None)
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class VesselActionResult:
    """Result of dispatching a normalized action to a Vessel connector.

    Attributes:
        ok:      Whether the action was accepted/executed by the world.
        detail:  Optional human-readable detail or error message.
        data:    Optional structured result payload from the connector.
    """

    ok: bool
    detail: str | None = field(default=None)
    data: Dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------------------
# Perception durability — telemetry log vs game-experience.
# ----------------------------------------------------------------------------
# Not every perceived event is worth persisting to the durable conversational
# history (``chat_history_cache``). A world streams a constant flow of ambient
# telemetry — things it *sees*, blocks it *gathers*, entities that come into
# *proximity*, mobs that *spawn* — which is useful only as live ambient
# grounding (the in-memory perception ring, capped in the prompt) and never as
# a lasting record. Persisting it bloats the vessel history with pure log noise
# and, at scale, drowns the genuinely memorable moments (player conversation,
# taking damage, dying) and Synth's own volition, while also being re-loaded at
# every restart.
#
# ``EPHEMERAL_EVENT_TYPES`` is the world-agnostic set of event kinds treated as
# *pure log*: recorded in the activity log and surfaced live via the perception
# ring, but NOT written to the durable chat history. Any event kind not in this
# set is treated as *durable game-experience* and persisted normally — a safe
# default so a new/unknown event kind is never silently lost.
#
# Classification is purely STRUCTURAL: it keys off the normalized
# ``event_type`` (a contract enum on :class:`PerceptionEvent`), never the free
# text of the summary — so it works identically in any language and any world.
# A real in-world player ``chat`` carries an actor and is always durable; that
# distinction is enforced separately at the ingestion point (actor presence).
EPHEMERAL_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "sighting",  # "you notice a block/entity nearby" — ambient scenery
        "gather",  # picked up / mined a block — routine motor telemetry
        "proximity",  # an entity drifted into range — ambient presence
        "spawn",  # a mob spawned nearby — ambient presence
        "movement",  # the body moved — pure motor telemetry
        "status",  # periodic self-status snapshot — pure telemetry
        "observation_followup",  # internal observe → concrete-action cognition
    }
)


def is_ephemeral_event(event_type: str | None) -> bool:
    """Return ``True`` for pure-log telemetry that must NOT persist to history.

    Structural classification on the normalized ``event_type`` only (never the
    summary text), so it is language- and world-agnostic. Unknown/None event
    kinds default to durable (``False``) so nothing new is silently dropped.
    """
    if not event_type:
        return False
    return event_type in EPHEMERAL_EVENT_TYPES


# Callback the interface passes to the connector so inbound world events can be
# injected into the message chain. The connector calls it for every perceived
# event; the interface applies salience filtering + enqueue.
PerceptionCallback = Callable[[PerceptionEvent], Any]


#: ``motor_step`` reasons that mean "I did nothing because the body is free" (as opposed to busy,
#: in danger or broken). Only then does the Vessel offer the body to ``passive_step``.
MOTOR_IDLE_REASONS: frozenset[str] = frozenset({"no_goal", "no_motor_step"})


class VesselConnectorBase(ABC):
    """Abstract base for all Rift Vessel connectors.

    The Vessel core component/interface calls these methods and handles everything
    else (salience filtering, chain injection, session tracking, activity
    logging, end-of-session diary flush).
    """

    display_name: str = "Unnamed Vessel"

    # Human-readable reason for the most recent failed :meth:`connect`. A
    # connector should set this (and clear it on success / at the start of a
    # new attempt) so the core component can tell Synth — and the requester —
    # WHY entering the world failed, instead of a generic error. ``None`` when
    # there is no failure to report.
    last_error: str | None = None

    #: True when this world is somewhere the vessel LIVES rather than a session it visits: the chat of one visit is
    #: still there on the next (a person in a room; a Minecraft run is a fresh start each time, which is why the
    #: default is False). :meth:`VesselInterface.end_session` skips the chat purge for a connector that sets it, and
    #: the player clears it by hand (:meth:`forget_memory`). The lived-experience diary is unaffected either way.
    remembers_chat: bool = False

    async def _explore_deliver(self, event: Dict[str, Any]) -> bool:
        """Hand the event of a finished walk (``synth_sdk.exploration``) to the Vessel as a
        perception event. ``False``: nobody is listening."""
        callback = getattr(self, "_on_event", None)
        if callback is None:
            return False
        out = callback(
            PerceptionEvent(
                environment=str(event.get("environment") or ""),
                event_type=str(event.get("event_type") or ""),
                summary=str(event.get("summary") or ""),
                actor=event.get("actor"),
                salience=event.get("salience"),
                data=dict(event.get("data") or {}),
            )
        )
        if asyncio.iscoroutine(out):
            await out
        return True

    async def forget_memory(self, environment: str, world: Any = None) -> bool:
        """Clear this world's remembered chat (the in-memory context AND the durable history).

        Generic for every rift adapter: the adapter passes its environment name (and its world identity, if it
        has one); the Vessel interface owns where the chat lives. True when something was cleared.
        """
        try:
            from core.core_initializer import INTERFACE_REGISTRY

            iface = INTERFACE_REGISTRY.get("vessel")
            if iface is None or not hasattr(iface, "forget_chat"):
                return False
            return bool(await iface.forget_chat(environment, world))
        except Exception as exc:  # pragma: no cover - defensive
            from core.logging_utils import log_warning

            log_warning(f"[vessel_base] forget_memory({environment}) failed: {exc}")
            return False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @abstractmethod
    async def connect(
        self,
        settings: Dict[str, Any],
        on_event: PerceptionCallback,
    ) -> bool:
        """Connect to the world and start streaming perception events.

        Args:
            settings:  Connector-specific configuration (host, port, creds, ...),
                       typically parsed from ``VESSEL_SETTINGS``.
            on_event:  Callback the connector must invoke for every perceived
                       :class:`PerceptionEvent`. The interface handles salience
                       filtering and message-chain injection.

        Returns:
            ``True`` if the connection succeeded and the vessel is embodied.
            On failure return ``False`` **and** set :attr:`last_error` to a
            human-readable reason so the caller can surface it.
        """

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect from the world and release resources (idempotent)."""

    # ------------------------------------------------------------------
    # Action + perception
    # ------------------------------------------------------------------

    @abstractmethod
    async def act(
        self,
        action: str,
        payload: Dict[str, Any],
    ) -> VesselActionResult:
        """Execute a normalized action inside the world.

        Args:
            action:   Normalized action name without the ``vessel_`` prefix,
                      e.g. ``"say"``, ``"move"``, ``"look"``, ``"use"``.
            payload:  Action fields (text, target, direction, ...).

        Returns:
            A :class:`VesselActionResult`. Must never raise for a normal
            in-world failure — return ``ok=False`` with a ``detail`` instead.
        """

    # ------------------------------------------------------------------
    # Deliberate-action busy tracking
    # ------------------------------------------------------------------

    # Count of cognition-driven (deliberate) actions currently in flight on
    # this connector. Class-level default — the first in-flight mark shadows
    # it with an instance attribute. See :meth:`act_deliberate`.
    _deliberate_in_flight: int = 0

    @property
    def deliberate_action_in_flight(self) -> bool:
        """``True`` while a cognition-driven action is executing on the body.

        A fast motor/reflex layer (``motor_step``) must yield while this is
        set: re-issuing its own movement commands mid-action would pre-empt
        the deliberate verb (observed live in Minecraft: the 3 s motor tick's
        ``goto`` replaced the pathfinder goal of an in-flight
        ``collect_block``, which aborted with "The goal was changed before it
        could be completed!"). A survival guard must be evaluated *before*
        this check so danger still pre-empts deliberation.
        """
        return self._deliberate_in_flight > 0

    async def act_deliberate(
        self,
        action: str,
        payload: Dict[str, Any],
    ) -> VesselActionResult:
        """Run a **cognition-driven** action, marking the body busy meanwhile.

        This is the entry point the core Vessel plugin uses for LLM-chosen
        actions. It behaves exactly like :meth:`act` but keeps
        :attr:`deliberate_action_in_flight` set for the whole dispatch —
        including long-running verbs (``collect_block`` can run for the full
        bridge budget) — so the fast motor reflex defers instead of fighting
        the deliberate act for control of the body. Reflex-internal dispatches
        (``motor_step`` movement, a survival guard) call :meth:`act` directly
        and never mark themselves deliberate.
        """
        self._deliberate_in_flight += 1
        try:
            return await self.act(action, payload)
        finally:
            self._deliberate_in_flight -= 1

    async def get_embodiment_assets(
        self, wanted_animations: List[str] | None = None
    ) -> Dict[str, Any] | None:
        """Describe Synth's **body** for a world that draws it (optional).

        Most worlds draw the avatar themselves (Minecraft has its own player model)
        and never need this. A world that renders Synth (RetroXR) asks for it:
        the connector answers with the active skin's model, the animations the
        world named (``wanted_animations``) and where to download them (the Karada
        ``/skins`` files, plus the hash manifest to skip what is cached). See
        :mod:`plugins.rift_vessel.embodiment_assets`. Nothing is ever pushed unasked.

        Optional override. Defaults to ``None`` (this world takes no body).
        """
        return None

    # A world whose body is a person in a room, not a bot with goals, opts into the IDLE
    # beat (see core.vessel_beat) instead of the will/action/goal beats and the motor tick:
    # when nobody is talking to Synth she is told what is around her and asked what she
    # wants to do. The world never scripts her; it only describes.
    uses_idle_beat: bool = False

    # Which of the Vessel's world-agnostic core verbs (say, move, look, use, attack, follow,
    # unfollow, respawn, status, observe) this world can really carry out. ``None`` means all of
    # them (the Minecraft default). A world that implements only some must say which: Synth is
    # shown nothing else, because an action she is offered and cannot do is an action she
    # wastes a turn on (a RetroXR body offered ``attack`` and ``observe`` answered neither).
    core_verbs: "frozenset[str] | None" = None

    # Descriptions this world gives some core verbs in place of the generic ones (``{verb: text}``; ``{world}`` is
    # filled in). The generic text is written for any world and reads like Minecraft: a world whose ``follow`` takes no
    # target, say, says so here instead of promising one. Optional; empty means the generic text for every verb.
    core_verb_descriptions: "Dict[str, str]" = {}

    # ``combine`` (put one thing into/onto another: a cartridge into a console) is an OPT-IN core verb: a world gets it
    # only by listing ``"combine"`` in ``core_verbs``. The connector then receives ``act("combine", {"target": ...,
    # "item": ... (optional: default what the body holds), "how": ... (optional free words)})`` and answers like any
    # other verb; what really happens is the world's own (a Minecraft connector would map it to crafting).

    def describe_surroundings(self) -> str | None:
        """Describe what is around the body, for the idle beat (optional).

        Plain text for Synth: the objects near her with where they are, who is near, what
        she holds. ``None`` or empty means there is nothing to say right now and no beat
        is sent. Only read when :attr:`uses_idle_beat` is true. Must never raise.
        """
        return None

    # Exploration (see synth_sdk/exploration.py): a connector that mixes in ``ExplorerMixin`` really
    # walks; the others answer these two for the interface and do nothing.
    explores: bool = False

    def set_explore_budget(self, seconds: float) -> None:
        """The interface tells the body how long a walk should last: until the next prompt. Default: ignored."""
        return None

    def idle_busy(self) -> bool:
        """Is the body busy with something that will end in a prompt of its own (a walk)? Default: no."""
        return False

    def idle_ready_since(self) -> float | None:
        """When the body became ready for idle beats, as ``time.monotonic()``; ``None`` = not yet (optional).

        The idle beat's clock starts here, so a body still being introduced (RetroXR: climbing out of the
        capsule) is not asked what it wants before it can do anything. Default: ready since always.
        """
        return 0.0

    async def idle_intention(self) -> "dict[str, Any] | None":
        """The aim Synth set herself and has not finished (``description``, ``note``), or ``None`` (optional).

        Handed to her in the idle prompt so a quiet moment continues from it. Default: this world keeps none.
        """
        return None

    def idle_journal(self) -> "list[tuple[float, str]]":
        """What the body did lately, oldest first: ``(time.monotonic() stamp, plain text)`` (optional).

        Handed back to Synth in the idle prompt as facts ("3 min ago: looked at the TV"), and counted by
        the interface to tell whether a beat ended in an action. Must never raise. Default: nothing.
        """
        return []

    async def get_world_state(self) -> WorldState | None:
        """Return the current :class:`WorldState`, or ``None`` if unavailable.

        Optional. Connectors that cannot cheaply snapshot state may skip this.
        """
        return None

    def describe_capabilities(self) -> Dict[str, Any]:
        """Return capability flags / metadata for the WebUI and prompt context.

        Optional override. Defaults to an empty dict.
        """
        return {}

    def get_world_actions(self) -> Dict[str, Dict[str, Any]]:
        """Return **world-specific** embodiment actions this connector adds.

        The core Vessel plugin already exposes the world-agnostic *core set*
        (``connect``, ``disconnect``, ``say``, ``move``, ``look``, ``use``,
        ``status``) that every embodied world shares. A connector may override
        this hook to declare **extra** verbs that only make sense in its world
        (e.g. Minecraft ``craft`` / ``mine``, Skyrim ``cast_spell`` / ``sneak``).

        The returned mapping uses the same schema shape as a plugin's
        ``get_supported_actions`` — keyed by the **bare verb** (no prefix), each
        value a dict with ``description`` / ``required_fields`` /
        ``optional_fields`` / ``security_level``. The core Vessel plugin
        namespaces the key as ``vessel_<world>_<verb>`` when exposing it and
        dispatches the verb back to :meth:`act`. Do **not** declare
        ``external_effects`` here — Vessel actions must stay on the normal
        (Fast-Lane) action path.

        Optional override. Defaults to an empty dict (core set only).
        """
        return {}

    def describe_world(self) -> Any:
        """Return this world's **card**: what the Vessel needs to consult what the world knows.

        A :class:`plugins.rift_vessel.knowledge_client.WorldCard` (or the same as a dict): the
        game and its version, the kinds of thing in it, the sources to consult (``world`` = ask
        :meth:`inspect`, ``notes`` = curated reference notes, ``mediawiki``, ``web_search``) and a
        line of style for distilling. The Vessel owns the *how* (order, cache, distilling, network,
        provenance); the connector only says *what* its world is and *where* its truth is. See
        ``docs/plugin_platform/vessel_knowledge_design.rst`` (a design still in evolution).

        What a card carries is **reference material, never a script**: it informs cognition and
        never dictates what Synth does (the spontaneity rule, AGENTS.md section 5c).

        Optional override. Defaults to ``None`` (this world consults nothing).
        """
        return None

    async def subject_terms(self, subject: Any) -> List[str]:
        """The titles to search for ``subject`` when its ``name`` is not one (an id the world
        spells differently from its wiki). World knowledge, so it is the connector's.

        Optional override. Defaults to no extra terms.
        """
        return []

    async def inspect(self, subject: Any) -> Dict[str, Any] | None:
        """What the game itself says about ``subject`` right now: ``{"title", "text"}`` or ``None``.

        The only source for what no wiki knows (a mod), and for real values. Used when the card
        lists a ``world`` source.

        Optional override. Defaults to ``None``.
        """
        return None

    def get_progression_stage(self) -> Dict[str, Any] | None:
        """Return the current progression stage + a *typical* next milestone.

        This is the world-agnostic **mechanism** side of the virtual-quest
        feature (AGENTS.md §5c, the Scope rule): the core asks "what stage am I
        at, and what usually comes next?" and each world supplies the answer
        from its own *content* — a game-specific tech-tree (e.g. the Minecraft
        adapter's ``quests.py``). It exists because worlds without a built-in
        quest system (like Minecraft) still benefit from a sense of direction
        toward their natural end-game.

        The return shape mirrors
        :func:`detect_stage` of the Minecraft extension (``mc_quests``)::

            {
                "stage_id": str,
                "stage_title": str,
                "next_id": str | None,
                "next_hint": str,      # plain-language next milestone
                "query": list[str],    # structural KB-query seed for next step
                "endgame": str,        # the ultimate-goal framing
            }

        **Spontaneity rule.** Whatever a world returns here is surfaced to
        cognition purely as *reference context* — never an engine that executes
        steps, never a dictated goal. Synth still authors its own goal freely
        and may skip, reorder or ignore the milestone entirely.

        Optional override. Defaults to ``None`` (the world has no tech-tree, so
        no progression context is surfaced).
        """
        return None

    async def motor_step(self, goal: Dict[str, Any] | None) -> Dict[str, Any]:
        """Take **one** fast, reflexive step of the body toward ``goal``.

        This is the *motorics* half of autonomy (see ``core.vessel_beat`` and
        AGENTS.md §5c): it is called on a short timer by the interface
        scheduler and must run with **no prompt and no cognition turn** — it
        just picks the single most sensible in-world move toward the active
        goal from the current :class:`WorldState` (using purely structural
        rules over affordances, never keyword/text matching) and performs it
        directly via :meth:`act`.

        The volition layer (the "will beat") decides *what* the goal is; this
        hook only decides *how* to inch toward it between will beats, so
        embodiment stays snappy and responsive. It must **never** create an
        Agent Lane task, a Drone, or a diary entry.

        Args:
            goal: The current active goal dict (``{"description", "note", ...}``)
                  or ``None`` when Synth has not set one yet.

        Returns:
            A small status dict, e.g. ``{"acted": True, "action": "wander"}`` or
            ``{"acted": False, "reason": "no_goal"}``. Optional override;
            defaults to a no-op so a connector without motorics never breaks the
            scheduler.

            A connector that did nothing *because the body is free* (no danger,
            no deliberate action in flight, nothing to pursue) answers with a
            reason in :data:`MOTOR_IDLE_REASONS`. That is the one signal the
            scheduler reads to offer the body to :meth:`passive_step`; any other
            reason (``deliberate_action_in_flight``, a survival result, an
            error) means the body is spoken for and passive activity is not
            offered.
        """
        return {"acted": False, "reason": "no_motorics"}

    async def passive_step(self, lease: Dict[str, Any]) -> Dict[str, Any]:
        """Take **one** low-risk step so the body stays alive while cognition is elsewhere.

        The lowest embodiment layer, below :meth:`motor_step` (see
        ``docs/rift_vessel.rst``, "Passive activity"). *Conscious cognition*
        decides what to want, the *motor tick* inches toward the goal, and
        *passive activity* is what a person's body does while their attention
        is on something else: walk about, handle what is within reach, keep
        the pose of someone who is there, not the pose of someone who left.

        The Vessel calls it only when :meth:`motor_step` has just answered with
        a reason in :data:`MOTOR_IDLE_REASONS` (the survival reflex, a
        deliberate action in flight and a pending goal have all had first
        refusal), the layer is enabled (``VESSEL_PASSIVE_ACTIVITY_ENABLED``) and
        no player has talked to Synth in the quiet window. It is a **lease**,
        not a commitment: ``lease`` is

            ``{"tick": n, "max_ticks": N, "expired": bool}``

        where ``tick`` counts the consecutive passive steps so far. A connector
        picks what to do (which thing, which verb: that is the world's own
        knowledge, the Vessel never names a verb or an item) and keeps working
        the same selection while ``expired`` is False; when ``expired`` is True
        it must let that selection go and not re-pick the very same one at
        once, so nothing is pursued forever. The Vessel restarts the count
        after an expired call.

        Same rules as :meth:`motor_step`: no prompt, no cognition turn, no
        Agent Lane task, no Drone, no diary entry; decide from structure
        (state, affordances, distances), never from the text of a goal. A
        connector must also yield on its own if the body became busy or unsafe
        since the motor step a moment ago.

        Returns:
            ``{"acted": True, "action": ..., "reason": "passive_activity"}`` when
            it did something, else ``{"acted": False, "reason": ...}``. The
            default is a no-op, so a world without passive activity is unchanged.
        """
        return {"acted": False, "reason": "no_passive_activity"}

    async def evaluate_goal_completion(
        self, goal: Dict[str, Any] | None, world_state: "WorldState | None"
    ) -> Dict[str, Any]:
        """Judge whether ``goal`` is already **satisfied** by the world state.

        This is the world-owned *judgement* half of the goal debrief (see
        ``core.vessel_goal_debrief`` and AGENTS.md §5c). The core debrief calls
        this on a slow timer with the active goal and the current
        :class:`WorldState`; if the connector reports the goal already fulfilled
        (e.g. the item Synth set out to craft is now sitting in the inventory),
        the core closes the goal deterministically so it does not linger
        ``active`` forever. Deciding *what counts as satisfied* — matching the
        goal's structural ``target_name`` / description-derived items against the
        live inventory or a scan — is a per-world detail and lives in the
        adapter, which is why the matching is allowed to use that world's own
        item/block ids (the no-keyword rule is about natural-language intent
        detection, not structural game ids).

        The reflex/debrief must never read the goal's free text for *intent*;
        matching against concrete world item ids is structural and permitted.

        Args:
            goal: The active goal dict, or ``None``.
            world_state: The current world state, or ``None``.

        Returns:
            A dict with at least ``{"satisfied": bool}``; may add a short
            structural ``reason``. Optional override; defaults to
            ``{"satisfied": False}`` so a world without a completion check never
            auto-closes a goal (and never breaks the debrief).
        """
        return {"satisfied": False}

    async def evaluate_goal_completion_from_history(
        self,
        goal: Dict[str, Any] | None,
        session_id: str | None,
        world_state: "WorldState | None" = None,
    ) -> Dict[str, Any]:
        """Judge whether ``goal`` was **achieved by actions taken this session**.

        Second, history-based half of the goal debrief (see
        ``core.vessel_goal_debrief`` and AGENTS.md §5c). The fast
        :meth:`evaluate_goal_completion` only sees the *present* world/inventory,
        so it can never confirm an objective whose outcome leaves no lasting
        inventory trace — placing blocks, killing a mob, saying something,
        travelling somewhere. This hook instead inspects the session's own
        audit trail (``vessel_activity_log``) for a **structurally matching
        successful action** toward the goal's concrete target and, if found,
        reports the goal satisfied.

        The matching is strictly structural — canonical game item/block ids and
        logged ``event_type`` / ``metadata`` fields — never a natural-language
        parse of the goal text or the log summary (the exact same game-id
        exception :meth:`evaluate_goal_completion` relies on).

        Args:
            goal: The active goal dict, or ``None``.
            session_id: The active vessel session id whose activity log to read,
                or ``None``.
            world_state: The current world state, or ``None`` (optional context).

        Returns:
            A dict with at least ``{"satisfied": bool}``; may add a short
            structural ``reason``. Optional override; defaults to
            ``{"satisfied": False}`` so a world without a history check never
            auto-closes a goal (and never breaks the debrief). Must be
            fully fail-safe.
        """
        return {"satisfied": False}

    async def get_active_goal(self) -> Dict[str, Any] | None:
        """Return the world's currently-active goal, or ``None``.

        Read-only accessor the core goal debrief uses to fetch the goal to
        supervise without knowing the world's goal-scope details. Optional
        override; defaults to ``None`` (a world with no goal store never runs
        the debrief). Fully fail-safe.
        """
        return None

    async def complete_active_goal(
        self, reason: str = "auto_completed"
    ) -> Dict[str, Any]:
        """Mark the world's active goal as done. Returns a small status dict.

        The core goal debrief calls this (never the goal store directly) so the
        world owns how a goal is scoped/closed. Optional override; defaults to a
        no-op ``{"status": "noop"}``. Fully fail-safe.
        """
        return {"status": "noop"}

    async def get_bases(self) -> List[Dict[str, Any]]:
        """Return the bases (homes) Synth registered in this world.

        A **base** is a place Synth chose to build, store resources, shelter,
        sleep, or set its respawn — common to most game worlds, so the *store*
        lives in the Rift Vessel core (:mod:`plugins.rift_vessel.vessel_bases`)
        while a world resolves it through this hook with its own scope tuple
        pinned. Read-only; used by the will/action/reflection prompts (so Synth
        remembers its home) and by the night-retreat survival reflex (so it can
        head home instead of walling itself in wherever it stands).

        Each base is a dict as returned by
        :func:`plugins.rift_vessel.vessel_bases.list_bases`
        (``{id, name, kind, anchor, box, note, ...}``); ``anchor`` is a
        structural ``{x, y, z}`` point. Optional override; defaults to ``[]``
        (a world with no base store simply has no home). Fully fail-safe:
        implementations must never raise (return ``[]`` on any error).
        """
        return []

    async def get_active_quest(self) -> Dict[str, Any] | None:
        """Return the world's currently-active quest (milestone), or ``None``.

        A **quest** is a longer-arc, ordered milestone Synth is working toward
        (e.g. one step of a Minecraft questline toward the Ender Dragon).
        Having a sense of *direction* is common to most game worlds, so the
        quest *store + mechanism* live in the Rift Vessel core
        (:mod:`plugins.rift_vessel.vessel_quests`) while a world resolves the
        active quest through this hook with its own scope tuple pinned and its
        own questline content registered.

        The returned dict is a quest as produced by
        :func:`plugins.rift_vessel.vessel_quests.get_active_quest`
        (``{quest_id, title, description, objectives, progress, ...}``). It is
        surfaced to cognition **only as reference** (the will/action/reflection
        prompts) — Synth still authors its own goal freely and may bind it to
        the quest or not (the spontaneity rule). Optional override; defaults to
        ``None`` (a world with no questline simply has no quest). Fully
        fail-safe: implementations must never raise (return ``None`` on error).
        """
        return None

    async def on_entity_killed(self, mob_kind: str) -> None:
        """Notify the connector that Synth defeated an entity of ``mob_kind``.

        The interface calls this when the world bridge reports a kill
        attributed to Synth's body (a structural mob id, never free text). A
        world with a questline uses it to advance any ``kill`` objective of the
        active quest via
        :func:`plugins.rift_vessel.vessel_quests.record_kill`. Optional
        override; defaults to a no-op (a world with no kill-tracked quest simply
        ignores it). Fully fail-safe: implementations must never raise.
        """
        return None

    @property
    def is_connected(self) -> bool:
        """Whether the connector currently holds a live world connection."""
        return False

    async def probe_external_liveness(self) -> bool:
        """Whether an **external body** for this world is already embodied.

        Some worlds keep the actual embodiment in a separate, longer-lived
        process than SyntH itself — e.g. the Minecraft Mineflayer bridge is a
        Node subprocess that survives a SyntH restart (and a brief connector
        drop) while the bot stays logged into the world. In that state the
        connector instance reports ``is_connected == False`` (it was just
        loaded and has no live socket), yet the world still holds Synth's body.

        This probe lets the interface's boot-time reattach adopt such an
        already-embodied body **without** starting anything: it must be a cheap,
        read-only check of the external body's own liveness (never spawn a
        bridge, never issue a connect). Default ``False`` — a world with no
        separate external process has nothing to adopt. Fully fail-safe:
        implementations must never raise (return ``False`` on any error).
        """
        return False

    def get_in_world_name(self) -> str | None:
        """Return the name Synth's body carries **inside this world**.

        This is the in-world nickname other players use to address her (e.g.
        the Minecraft bot username). It is used purely so that direct-address
        detection (:func:`core.mention_utils.is_synth_mentioned`) can recognise
        an in-world chat line that names her by her world nickname — the same
        activation mechanism the chat interfaces use, driven by a name rather
        than by keyword/intent matching, so it works in any language.

        Optional override. Defaults to ``None`` (no world-specific name, so
        only the persona name/aliases apply).
        """
        return None

    def get_world_identity(self) -> str | None:
        """Return a stable structural token identifying the **specific world /
        server** this connector is currently embodied in.

        A single game (``environment``) can host many distinct worlds/servers —
        two Minecraft servers, two Skyrim save files, etc. This token
        distinguishes them so that progression (goals) is scoped per concrete
        world: when Synth logs back into *the same* server she resumes where she
        was, and a different server starts its own progression.

        It becomes the ``<world>`` level of the canonical vessel interface path
        ``vessel/<game>/<world>[/<character>]`` and the ``world`` scope of the
        goal store. It must be:

        * **structural, not keyword-derived** — a server/level name the world
          itself reports, or a deterministic slug of the connection target
          (e.g. ``host_port``); never inferred from chat text;
        * **stable** across reconnects to the same world so goals resume;
        * **slug-safe** — no ``/`` (the interface path separator); the caller
          slugifies defensively, but return a clean token when possible.

        Optional override. Defaults to ``None`` (no per-world identity, so all
        of this game's worlds share the single ``world="none"`` scope — the
        legacy behaviour). Fully fail-safe: implementations must never raise.
        """
        return None

    def get_progression_context(self) -> list[str] | None:
        """Return **structural** query tokens describing Synth's current
        progression stage in this world, or ``None`` when unavailable.

        This is the *starter-goal* hook. In a quest-less game (Minecraft, a
        sandbox), when Synth logs in with **no active goal** there is nothing to
        seed the knowledge base with — so the will beat would author a goal
        blind. This hook lets an adapter surface a small set of structural
        tokens that describe *where Synth is in the game's progression* (derived
        from live telemetry only — inventory ids, tier markers, numeric
        state — **never** from chat text or free-text goal descriptions). Those
        tokens seed a knowledge-base lookup so the will beat can author a
        *progression-appropriate* first goal instead of a random one.

        The result is **reference material only**: it orients the suggestion,
        it is never a scripted objective — Synth still authors and may edit the
        goal freely (the spontaneity rule, AGENTS.md §5c).

        Optional override. Defaults to ``None`` (no progression signal, so the
        starter-goal seeding is skipped and the will beat authors from persona
        alone — the legacy behaviour). Fully fail-safe: implementations must
        never raise.
        """
        return None

    # ------------------------------------------------------------------
    # Setup hooks (optional)
    # ------------------------------------------------------------------

    def setup(self) -> None:
        """Called once when the connector is loaded. Warm up, probe, etc."""

    def teardown(self) -> None:
        """Called when the connector is unloaded or the app shuts down."""
