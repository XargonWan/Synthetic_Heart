"""Rift Vessel connectors that live in an extension (capability ``vessel.connector``).

The Vessel is in the Core: it owns the session, the salience filter, the beats, the diary and
the goals. What a *world* adds is a **connector**: a body that connects to the game or room,
turns what happens into perception events and carries out the actions the Vessel asks for.
An extension that declares ``[[provides.vessels]]`` and holds ``vessel.connector`` is offered to
the Vessel under the name it declared, next to any other connector, and nothing else in the
Vessel changes.

The Vessel calls a connector in two ways, and a remote one has to answer both:

* **Questions that take a moment** (``connect``, ``act``, ``motor_step``, ``passive_step``, the goal and quest
  lookups...) are coroutines. They become one ``vessel.call`` request to the extension.
* **Questions that are answered at once** (``is_connected``, ``idle_busy``,
  ``describe_surroundings``, the action table...) are plain methods called from synchronous
  code, so they cannot wait for a message. The extension keeps the Core's copy of them current
  by pushing a **state snapshot** (``vessel.state``) whenever one changes; the Core answers
  from the last snapshot. A key the extension never sent gets the connector base class's
  default.

What the extension sends the Core: ``vessel.perceive`` (an event of its world) and
``vessel.state`` (the snapshot). Both are accepted only for a connector the extension
declared, and perception only while the Vessel has the connector connected.

A world that opens the door from its side (a game client that connects to the synth, as
RetroXR's mod does) asks the Vessel to let her in: ``vessel.enter`` runs the same path as
the Vessel's own ``vessel_connect`` (session, perception callback, the call to the
connector's ``connect``) and returns the session id; ``vessel.leave`` ends it on purpose
(a goodbye, which writes the recap once). A socket that merely drops is *not* a leave: the
connector reports ``is_connected: false`` in its snapshot and the Vessel keeps the session
for its disconnect grace, as it does for any connector. ``vessel.describe_body`` describes
her body for a world that draws it (model, animations of her skin) and ``vessel.busy``
reports how long a verb kept the body busy, for the Vessel's pacing statistics. The Core
also records ``vessel.verb.*`` itself around every action it sends.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param, Session
from core.extensions.manifest import VesselProvision

CAP_VESSEL = "vessel.connector"
#: The largest snapshot the extension may push in one message.
MAX_STATE_BYTES = 64_000
#: How long each request may take, in seconds. Anything not listed gets the default.
TIMEOUTS = {
    "connect": 120.0,
    "disconnect": 30.0,
    "act": 130.0,
    "act_deliberate": 130.0,
    "motor_step": 20.0,
    "passive_step": 20.0,
    "inspect": 20.0,
    "subject_terms": 10.0,
    "get_embodiment_assets": 60.0,
}
DEFAULT_TIMEOUT = 30.0
#: How many rows of a visit's log one call returns.
MAX_ACTIVITY_ROWS = 2000
#: The questions the Vessel may ask a remote connector (``vessel.call``).
CALLABLE_METHODS = frozenset(
    {
        "connect",
        "disconnect",
        "act",
        "act_deliberate",
        "get_embodiment_assets",
        "idle_intention",
        "get_world_state",
        "subject_terms",
        "inspect",
        "motor_step",
        "passive_step",
        "evaluate_goal_completion",
        "evaluate_goal_completion_from_history",
        "get_active_goal",
        "complete_active_goal",
        "get_bases",
        "get_active_quest",
        "on_entity_killed",
        "probe_external_liveness",
        "set_explore_budget",
    }
)
#: The snapshot keys and what each answers on the connector.
STATE_KEYS = frozenset(
    {
        "is_connected",
        "last_error",
        "in_world_name",
        "world_identity",
        "progression_context",
        "progression_stage",
        "surroundings",
        "idle_busy",
        "idle_ready_since",
        "idle_journal",
        "idle_settled_since",
        "idle_act_starts",
        "body",
        "capabilities",
        "world_actions",
        "world_card",
        "uses_idle_beat",
        "core_verbs",
        "core_verb_descriptions",
    }
)


class VesselHost(Protocol):
    """What the Core offers to register a connector in."""

    def taken(self, name: str) -> bool:
        """True when a connector of another origin already holds ``name``."""
        ...

    def register(
        self, name: str, connector: Any, label: str, capabilities: dict[str, bool]
    ) -> None: ...

    def unregister(self, name: str) -> None: ...

    async def enter(self, name: str) -> dict[str, Any]:
        """Let the synth into the world ``name``: ``{"ok", "detail", "session_id"}``."""
        ...

    async def leave(self, name: str) -> dict[str, Any]:
        """End the visit to ``name`` on purpose: ``{"ok", "detail"}``."""
        ...

    async def describe_body(
        self, wanted_animations: list[str] | None
    ) -> dict[str, Any]:
        """Her body as a world draws it (model, the animations asked for, what is missing)."""
        ...

    async def forget_chat(self, name: str, world: str | None) -> bool:
        """Clear the chat the Vessel remembers for the world ``name`` (True: something went)."""
        ...

    async def activity(self, name: str, session_id: str) -> list[dict[str, Any]]:
        """The rows the Vessel logged for a visit to the world ``name``, oldest first."""
        ...

    def supersede_beats(self, name: str, world: str | None) -> None:
        """Drop the autonomous beats of the world ``name`` that are still waiting."""
        ...

    def settings(self) -> dict[str, Any]:
        """The Vessel's own tunables (``VESSEL_*``): what any world's connector may follow."""
        ...


def connector_class() -> type:
    """The proxy class. Built here so importing this module needs no Vessel code."""
    from plugins.rift_vessel.vessel_base import (
        PerceptionEvent,
        VesselActionResult,
        VesselConnectorBase,
        WorldState,
    )

    class RemoteVesselConnector(VesselConnectorBase):
        """A connector whose body an extension runs."""

        def __init__(self, session: Session, spec: VesselProvision) -> None:
            self._session, self._spec = session, spec
            self._spec_network: tuple[str, ...] = session.manifest.permissions.network
            self.display_name = spec.label or spec.name
            self.remembers_chat = spec.remembers_chat
            self.last_error = None
            #: The last snapshot the extension pushed (``STATE_KEYS``).
            self.mirror: dict[str, Any] = {}
            self._on_event: Callable[[Any], Any] | None = None

        # ------------------------------------------------------------ plumbing

        def _gone(self) -> bool:
            return self._session.peer.closed

        async def _ask(self, method: str, args: dict[str, Any] | None = None) -> Any:
            if method not in CALLABLE_METHODS:
                raise RpcError(ErrorCode.INVALID_PARAMS, f"unknown method {method!r}")
            if self._gone():
                raise RpcError(
                    ErrorCode.INTERNAL_ERROR,
                    f"the extension of connector {self._spec.name!r} is not running",
                )
            return await self._session.call(
                "vessel.call",
                {"name": self._spec.name, "method": method, "args": args or {}},
                timeout=TIMEOUTS.get(method, DEFAULT_TIMEOUT),
            )

        async def _answer(
            self, method: str, args: dict[str, Any] | None, default: Any
        ) -> Any:
            """The extension's answer, or ``default`` when it could not give one."""
            try:
                return await self._ask(method, args)
            except RpcError as exc:
                self.last_error = str(exc)
                return default

        def _mirrored(self, key: str, default: Any) -> Any:
            if key in self.mirror:
                return self.mirror[key]
            return default

        def apply_state(self, state: dict[str, Any]) -> None:
            self.mirror.update({k: v for k, v in state.items() if k in STATE_KEYS})
            if "last_error" in state:
                error = state["last_error"]
                self.last_error = str(error) if error else None

        async def emit(self, event: dict[str, Any]) -> bool:
            """Hand a perceived event to the Vessel. False when nobody is listening."""
            callback = self._on_event
            if callback is None:
                return False
            built = PerceptionEvent(
                environment=str(event.get("environment") or self._spec.name),
                event_type=str(event.get("event_type") or ""),
                summary=str(event.get("summary") or ""),
                actor=(str(event["actor"]) if event.get("actor") else None),
                salience=(
                    float(event["salience"])
                    if isinstance(event.get("salience"), (int, float))
                    else None
                ),
                data=dict(event.get("data") or {}),
            )
            result = callback(built)
            if asyncio.iscoroutine(result):
                await result
            return True

        # ---------------------------------------------------------- lifecycle

        async def connect(self, settings: dict[str, Any], on_event: Any) -> bool:
            self.last_error = None
            self._on_event = on_event
            try:
                result = await self._ask("connect", {"settings": settings})
            except RpcError as exc:
                self.last_error = str(exc)
                self._on_event = None
                return False
            ok = bool(result.get("ok")) if isinstance(result, dict) else bool(result)
            if isinstance(result, dict):
                if isinstance(result.get("state"), dict):
                    self.apply_state(result["state"])
                if result.get("error"):
                    self.last_error = str(result["error"])
            if not ok:
                self._on_event = None
            return ok

        async def disconnect(self) -> None:
            self._on_event = None
            self.mirror["is_connected"] = False
            if self._gone():
                return
            await self._answer("disconnect", None, None)

        # ----------------------------------------------------------- the body

        async def _act_timed(
            self, method: str, action: str, payload: dict[str, Any]
        ) -> Any:
            """Ask the extension to act and record how it went (``vessel.verb.*``).

            Recorded here, on the Core's side of the call, so the series do not depend on an
            adapter keeping them and are the same for every world.
            """
            from core import stats_registry as stats

            started = time.monotonic()
            try:
                raw = await self._ask(method, {"action": action, "payload": payload})
            except RpcError as exc:
                stats.incr(
                    "vessel.verb.timeout"
                    if exc.code == ErrorCode.TIMEOUT
                    else "vessel.verb.failed",
                    verb=action,
                )
                return VesselActionResult(ok=False, detail=str(exc))
            result = _action_result(raw, VesselActionResult)
            stats.observe(
                "vessel.verb.seconds", time.monotonic() - started, verb=action
            )
            stats.incr(
                "vessel.verb.ok" if result.ok else "vessel.verb.failed", verb=action
            )
            return result

        async def act(self, action: str, payload: dict[str, Any]) -> Any:
            return await self._act_timed("act", action, payload)

        async def act_deliberate(self, action: str, payload: dict[str, Any]) -> Any:
            return await self._act_timed("act_deliberate", action, payload)

        async def get_embodiment_assets(
            self, wanted_animations: list[str] | None = None
        ) -> dict[str, Any] | None:
            result = await self._answer(
                "get_embodiment_assets", {"wanted_animations": wanted_animations}, None
            )
            return dict(result) if isinstance(result, dict) else None

        async def get_world_state(self) -> Any:
            result = await self._answer("get_world_state", None, None)
            if not isinstance(result, dict):
                return None
            return WorldState(
                environment=str(result.get("environment") or self._spec.name),
                health=result.get("health"),
                position=result.get("position"),
                possible_actions=[str(a) for a in result.get("possible_actions") or []],
                flags=dict(result.get("flags") or {}),
                extra=dict(result.get("extra") or {}),
            )

        # ---------------------------------------------------- the idle layer

        async def idle_intention(self) -> dict[str, Any] | None:
            result = await self._answer("idle_intention", None, None)
            return dict(result) if isinstance(result, dict) else None

        def idle_busy(self) -> bool:
            return bool(self._mirrored("idle_busy", False))

        def idle_ready_since(self) -> float | None:
            value = self._mirrored("idle_ready_since", 0.0)
            return float(value) if isinstance(value, (int, float)) else None

        def idle_journal(self) -> list[tuple[float, str]]:
            return [
                (float(t), str(line))
                for t, line in (
                    item
                    for item in self._mirrored("idle_journal", [])
                    if isinstance(item, (list, tuple)) and len(item) == 2
                )
            ]

        def idle_settled_since(self) -> float:
            value = self._mirrored("idle_settled_since", 0.0)
            return float(value) if isinstance(value, (int, float)) else 0.0

        def idle_act_starts(self) -> list[float]:
            return [
                float(t)
                for t in self._mirrored("idle_act_starts", [])
                if isinstance(t, (int, float))
            ]

        def idle_body_eta(self) -> float | None:
            """Seconds until her body is done with what it is doing: 0.0 when it is, an
            estimate from how long the last such verbs took, ``None`` when that is not
            known. A body "busy" for over a minute is taken as stuck (0.0), so a flag that
            never clears cannot freeze the beat. The extension reports the facts
            (``body``: ``settled``, ``busy_since``, ``last_verb``, on the same monotonic
            clock); the estimate is the Core's, from its own statistics."""
            body = self._mirrored("body", None)
            if not isinstance(body, dict) or body.get("settled", True):
                return 0.0
            from core import stats_registry as stats
            from core.vessel_beat import BODY_BUSY_MAX_SEC

            since = body.get("busy_since")
            now = time.monotonic()
            busy_for = now - float(since) if isinstance(since, (int, float)) else 0.0
            if busy_for > BODY_BUSY_MAX_SEC:
                return 0.0
            seen = stats.get_stats().timing(
                "body.busy_seconds",
                max_age=3600.0,
                verb=str(body.get("last_verb") or "none"),
            )
            if seen["count"] < 3:
                return None
            return max(0.0, float(seen["p50"]) - busy_for)

        def set_explore_budget(self, seconds: float) -> None:
            try:
                asyncio.get_running_loop().create_task(
                    self._answer("set_explore_budget", {"seconds": seconds}, None)
                )
            except RuntimeError:
                return

        async def motor_step(self, goal: dict[str, Any] | None) -> dict[str, Any]:
            result = await self._answer(
                "motor_step", {"goal": goal}, {"acted": False, "reason": "no_motorics"}
            )
            return (
                dict(result)
                if isinstance(result, dict)
                else {"acted": False, "reason": "no_motorics"}
            )

        async def passive_step(self, lease: dict[str, Any]) -> dict[str, Any]:
            result = await self._answer(
                "passive_step",
                {"lease": lease},
                {"acted": False, "reason": "no_passive_activity"},
            )
            return (
                dict(result)
                if isinstance(result, dict)
                else {"acted": False, "reason": "no_passive_activity"}
            )

        # ----------------------------------------- what the world tells about itself

        def describe_surroundings(self) -> str | None:
            value = self._mirrored("surroundings", None)
            return str(value) if value else None

        def describe_capabilities(self) -> dict[str, Any]:
            return dict(self._mirrored("capabilities", {}))

        def get_world_actions(self) -> dict[str, dict[str, Any]]:
            return dict(self._mirrored("world_actions", {}))

        def describe_world(self) -> Any:
            """The card the extension pushed (``None`` until it has: nothing to consult)."""
            return self._mirrored("world_card", None)

        @property
        def knowledge_hosts(self) -> set[str]:
            """The hosts the extension's manifest declares (``permissions.network``), the only
            ones the Vessel reaches for it when it consults the wikis the card names."""
            return {
                item.rsplit(":", 1)[0].lower()
                for item in self._spec_network
                if item.endswith(":443")
            }

        async def subject_terms(self, subject: Any) -> list[str]:
            result = await self._answer(
                "subject_terms", {"subject": _subject_dict(subject)}, []
            )
            return [str(t) for t in result or [] if str(t).strip()]

        async def inspect(self, subject: Any) -> dict[str, Any] | None:
            result = await self._answer(
                "inspect", {"subject": _subject_dict(subject)}, None
            )
            return dict(result) if isinstance(result, dict) else None

        def get_progression_stage(self) -> dict[str, Any] | None:
            value = self._mirrored("progression_stage", None)
            return dict(value) if isinstance(value, dict) else None

        def get_progression_context(self) -> list[str] | None:
            value = self._mirrored("progression_context", None)
            return [str(v) for v in value] if isinstance(value, list) else None

        # ----------------------------------------------------- goals and quests

        async def evaluate_goal_completion(
            self, *args: Any, **kwargs: Any
        ) -> dict[str, Any]:
            result = await self._answer(
                "evaluate_goal_completion",
                {"args": list(args), "kwargs": kwargs},
                {"satisfied": False},
            )
            return dict(result) if isinstance(result, dict) else {"satisfied": False}

        async def evaluate_goal_completion_from_history(
            self, *args: Any, **kwargs: Any
        ) -> dict[str, Any]:
            result = await self._answer(
                "evaluate_goal_completion_from_history",
                {"args": list(args), "kwargs": kwargs},
                {"satisfied": False},
            )
            return dict(result) if isinstance(result, dict) else {"satisfied": False}

        async def get_active_goal(self) -> dict[str, Any] | None:
            result = await self._answer("get_active_goal", None, None)
            return dict(result) if isinstance(result, dict) else None

        async def complete_active_goal(
            self, *args: Any, **kwargs: Any
        ) -> dict[str, Any]:
            result = await self._answer(
                "complete_active_goal",
                {"args": list(args), "kwargs": kwargs},
                {"status": "noop"},
            )
            return dict(result) if isinstance(result, dict) else {"status": "noop"}

        async def get_bases(self) -> list[dict[str, Any]]:
            result = await self._answer("get_bases", None, [])
            return [dict(b) for b in result or [] if isinstance(b, dict)]

        async def get_active_quest(self) -> dict[str, Any] | None:
            result = await self._answer("get_active_quest", None, None)
            return dict(result) if isinstance(result, dict) else None

        async def on_entity_killed(self, mob_kind: str) -> None:
            await self._answer("on_entity_killed", {"mob_kind": mob_kind}, None)

        # ------------------------------------------------------------- liveness

        @property
        def is_connected(self) -> bool:
            return (not self._gone()) and bool(self._mirrored("is_connected", False))

        async def probe_external_liveness(self) -> bool:
            if self._gone():
                return False
            return bool(await self._answer("probe_external_liveness", None, False))

        # What the Vessel reads off a connector besides the contract's methods.
        @property
        def uses_idle_beat(self) -> bool:
            return bool(self._mirrored("uses_idle_beat", False))

        @property
        def core_verbs(self) -> frozenset[str] | None:
            """The Core verbs this world offers; ``None``: it does not restrict itself."""
            value = self._mirrored("core_verbs", None)
            return frozenset(str(v) for v in value) if isinstance(value, list) else None

        @property
        def core_verb_descriptions(self) -> dict[str, str]:
            return {
                str(k): str(v)
                for k, v in dict(self._mirrored("core_verb_descriptions", {})).items()
            }

        def get_in_world_name(self) -> str | None:
            value = self._mirrored("in_world_name", None)
            return str(value) if value else None

        def get_world_identity(self) -> str | None:
            value = self._mirrored("world_identity", None)
            return str(value) if value else None

    return RemoteVesselConnector


def _subject_dict(subject: Any) -> dict[str, Any]:
    to_dict = getattr(subject, "to_dict", None)
    return dict(to_dict()) if callable(to_dict) else dict(subject)


def _action_result(raw: Any, cls: Any) -> Any:
    if isinstance(raw, dict):
        return cls(
            ok=bool(raw.get("ok")),
            detail=(str(raw["detail"]) if raw.get("detail") is not None else None),
            data=dict(raw.get("data") or {}),
        )
    return cls(ok=bool(raw))


def _owned(session: Session) -> dict[str, Any]:
    return session.state.setdefault("vessels", {})


def register_vessel_api(gateway: Gateway, host: VesselHost | None = None) -> None:
    """Register the ``vessel.*`` methods on the gateway (``host`` serves enter/leave/body)."""

    def connector(ctx: CallContext, name: str) -> Any:
        found = _owned(ctx.session).get(name)
        if found is None:
            gateway.record(ctx.extension_id, "vessel", "denied", name)
            raise RpcError(
                ErrorCode.PERMISSION_DENIED,
                f"{name!r} is not a connector you declared",
            )
        return found

    async def perceive(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        remote = connector(ctx, args["name"])
        event = args["event"]
        if not isinstance(event, dict) or not str(event.get("event_type") or ""):
            raise RpcError(ErrorCode.INVALID_PARAMS, "event needs an event_type")
        return {"accepted": await remote.emit(event)}

    async def state(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        remote = connector(ctx, args["name"])
        snapshot = args["state"]
        if not isinstance(snapshot, dict):
            raise RpcError(ErrorCode.INVALID_PARAMS, "state must be an object")
        try:
            size = len(json.dumps(snapshot, separators=(",", ":"), allow_nan=False))
        except (TypeError, ValueError):
            raise RpcError(ErrorCode.INVALID_PARAMS, "state is not valid JSON")
        if size > MAX_STATE_BYTES:
            raise RpcError(
                ErrorCode.QUOTA_EXCEEDED,
                f"state is larger than {MAX_STATE_BYTES} bytes",
            )
        remote.apply_state(snapshot)
        return {"keys": sorted(k for k in snapshot if k in STATE_KEYS)}

    def need_host() -> VesselHost:
        if host is None:
            raise RpcError(ErrorCode.UNAVAILABLE, "the Vessel is not running")
        return host

    async def enter(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        connector(ctx, args["name"])
        result = await need_host().enter(args["name"])
        gateway.record(
            ctx.extension_id, "vessel", "enter", f"{args['name']} ok={result.get('ok')}"
        )
        return result

    async def leave(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        connector(ctx, args["name"])
        return await need_host().leave(args["name"])

    async def describe_body(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        connector(ctx, args["name"])
        wanted = args.get("wanted_animations")
        names: list[str] | None = (
            [str(n)[:80] for n in wanted[:200]] if isinstance(wanted, list) else None
        )
        return await need_host().describe_body(names)

    async def forget_chat(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        remote = connector(ctx, args["name"])
        cleared = await need_host().forget_chat(
            args["name"], remote.get_world_identity()
        )
        return {"cleared": bool(cleared)}

    async def activity(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        connector(ctx, args["name"])
        rows = await need_host().activity(args["name"], args["session_id"])
        return {"rows": rows[:MAX_ACTIVITY_ROWS]}

    async def settings(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        connector(ctx, args["name"])
        return {"values": need_host().settings()}

    async def supersede_beats(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        remote = connector(ctx, args["name"])
        need_host().supersede_beats(args["name"], remote.get_world_identity())
        return {"superseded": True}

    async def busy(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        connector(ctx, args["name"])
        from core import stats_registry as stats

        stats.observe("body.busy_seconds", float(args["seconds"]), verb=args["verb"])
        return {"recorded": True}

    gateway.register(
        ApiMethod(
            "vessel.enter",
            CAP_VESSEL,
            (Param("name", "str", max_length=40),),
            enter,
            "Let the synth into the world of a connector you declared (a client that "
            "connected to her): the Vessel opens the session and returns its id.",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.forget_chat",
            CAP_VESSEL,
            (Param("name", "str", max_length=40),),
            forget_chat,
            "Clear the chat the Vessel remembers for your world (the player asked her to "
            "forget it).",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.activity",
            CAP_VESSEL,
            (
                Param("name", "str", max_length=40),
                Param("session_id", "str", max_length=128),
            ),
            activity,
            "What she did and what happened in one visit to your world (the Vessel's log of it, "
            "oldest first: event type, summary, structured metadata).",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.settings",
            CAP_VESSEL,
            (Param("name", "str", max_length=40),),
            settings,
            "The Vessel's own settings (VESSEL_*: self-preservation, bases, quests...) that "
            "any world's connector may follow, as the operator set them. Read only.",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.supersede_beats",
            CAP_VESSEL,
            (Param("name", "str", max_length=40),),
            supersede_beats,
            "Drop the autonomous beats of your world that are still waiting: they were built "
            "against a world that has moved on (a goal was just set).",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.leave",
            CAP_VESSEL,
            (Param("name", "str", max_length=40),),
            leave,
            "End the visit to your world on purpose; the recap is written once.",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.describe_body",
            CAP_VESSEL,
            (
                Param("name", "str", max_length=40),
                Param("wanted_animations", "json", required=False),
            ),
            describe_body,
            "Her body as a world draws it: model, the animations of her skin you ask for.",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.busy",
            CAP_VESSEL,
            (
                Param("name", "str", max_length=40),
                Param("seconds", "float", minimum=0, maximum=3600),
                Param("verb", "str", max_length=40),
            ),
            busy,
            "Report how long a verb kept her body busy (the Vessel's pacing statistics).",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.perceive",
            CAP_VESSEL,
            (
                Param("name", "str", max_length=40),
                Param("event", "object"),
            ),
            perceive,
            "Tell the Vessel about something that happened in the world.",
        )
    )
    gateway.register(
        ApiMethod(
            "vessel.state",
            CAP_VESSEL,
            (
                Param("name", "str", max_length=40),
                Param("state", "object"),
            ),
            state,
            "Update the Core's copy of the answers it gives without asking you.",
        )
    )


def attach_vessels(
    gateway: Gateway,
    host: VesselHost,
    *,
    warn: Callable[[str], None] | None = None,
) -> None:
    """Offer an extension's connectors to the Vessel while it is connected."""

    def on_attach(session: Session) -> None:
        specs = session.manifest.provides.vessels
        if not specs or not session.allowed(CAP_VESSEL):
            return
        cls = connector_class()
        added: list[str] = []
        for spec in specs:
            if host.taken(spec.name):
                if warn is not None:
                    warn(
                        f"[extensions] {session.extension_id}: connector {spec.name!r} "
                        "is already provided by another source; skipped"
                    )
                continue
            remote = cls(session, spec)
            _owned(session)[spec.name] = remote
            host.register(
                spec.name,
                remote,
                spec.label or spec.name,
                {flag: True for flag in spec.capabilities},
            )
            added.append(spec.name)

        async def cleanup() -> None:
            for name in added:
                _owned(session).pop(name, None)
                host.unregister(name)

        if added:
            session.on_close(cleanup)

    gateway.on_attach.append(on_attach)


class CoreVesselHost:
    """``VesselHost`` backed by the Core's Vessel registry."""

    @staticmethod
    def _registry() -> Any:
        from core.vessel_registry import VESSEL_REGISTRY

        return VESSEL_REGISTRY

    def taken(self, name: str) -> bool:
        registry = self._registry()
        if name not in registry.get_available_connectors():
            return False
        instance = registry.get_instance(name)
        return not type(instance).__name__ == "RemoteVesselConnector"

    def register(
        self, name: str, connector: Any, label: str, capabilities: dict[str, bool]
    ) -> None:
        self._registry().register_instance(
            name,
            connector,
            label=label,
            capabilities=capabilities,
        )

    def unregister(self, name: str) -> None:
        self._registry().unregister_connector(name)

    @staticmethod
    def _plugin() -> Any:
        from core.core_initializer import PLUGIN_REGISTRY

        plugin = PLUGIN_REGISTRY.get("vessel_plugin")
        if plugin is None:
            raise RpcError(
                ErrorCode.UNAVAILABLE, "the Rift Vessel plugin is not running"
            )
        return plugin

    @staticmethod
    def _outcome(result: Any) -> dict[str, Any]:
        data = dict(getattr(result, "data", None) or {})
        return {
            "ok": bool(getattr(result, "ok", False)),
            "detail": getattr(result, "detail", None),
            "session_id": data.get("session_id"),
        }

    async def enter(self, name: str) -> dict[str, Any]:
        return self._outcome(await self._plugin().connect_world(connector_name=name))

    async def leave(self, name: str) -> dict[str, Any]:
        return self._outcome(await self._plugin().disconnect_world(connector_name=name))

    async def describe_body(
        self, wanted_animations: list[str] | None
    ) -> dict[str, Any]:
        from plugins.rift_vessel.embodiment_assets import describe_assets

        body = await describe_assets(wanted_animations)
        name = self._persona_name()
        if isinstance(body, dict) and name:
            # So the world can label her lines with it (absent: the world says "SyntH").
            body["name"] = name
        return body

    @staticmethod
    def _persona_name() -> str:
        try:
            from core.persona_manager import get_persona_manager

            manager = get_persona_manager()
            persona = manager.get_current_persona() if manager else None
            return str(getattr(persona, "name", "") or "").strip()
        except Exception:  # noqa: BLE001 - a body without a name is still a body
            return ""

    async def activity(self, name: str, session_id: str) -> list[dict[str, Any]]:
        from core.vessel_diary_compactor import load_activity_rows

        rows = await load_activity_rows(session_id, name)
        return [
            {
                "event_type": row.get("event_type"),
                "summary": row.get("summary"),
                "metadata": row.get("metadata"),
                "created_at": str(row.get("created_at") or ""),
            }
            for row in rows
        ]

    def settings(self) -> dict[str, Any]:
        from core.config_manager import config_registry

        values: dict[str, Any] = {}
        for item in config_registry.export_definitions():
            key = str(item.get("key") or "")
            if (
                key.startswith("VESSEL_")
                and item.get("component") == "vessel_plugin"
                and not item.get("sensitive")
            ):
                values[key] = item.get("value")
        return values

    def supersede_beats(self, name: str, world: str | None) -> None:
        from core.interface_path_utils import build_interface_path
        from core.message_queue import _supersede_pending_vessel_beats
        from interface.vessel_interface import _slugify_world_token

        _supersede_pending_vessel_beats(
            build_interface_path("vessel", name, _slugify_world_token(world))
        )

    async def forget_chat(self, name: str, world: str | None) -> bool:
        from core.core_initializer import INTERFACE_REGISTRY

        iface = INTERFACE_REGISTRY.get("vessel")
        if iface is None or not hasattr(iface, "forget_chat"):
            return False
        return bool(await iface.forget_chat(name, world))
