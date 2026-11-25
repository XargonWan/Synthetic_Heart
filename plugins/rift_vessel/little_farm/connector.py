"""Little Farm Rift Vessel connector (wave 2 staged candidate).

A *thin* adapter over the frozen Little Farm bridge listener
(:mod:`plugins.rift_vessel.little_farm.listener`, protocol v1).  The connector:

* attaches to the already-listening lifecycle listener (never starts a second
  one, never creates a parallel message queue),
* exposes only core verbs it really implements (``status``, ``observe``),
* advertises world verbs only for capabilities the connected game offered AND
  only while the farm is ready and the mode permits them,
* maps terminal listener results to :class:`VesselActionResult` (``pending`` /
  ``unknown`` are never success) and preserves the bridge envelope
  (``intent_id`` / ``session_id`` / ``world_epoch`` / ``attempt_id``) so an
  unknown mutation can be reconciled,
* keeps mutations stable: an optional ``intent_id`` is honoured, otherwise one
  is generated and returned, and no second mutation is accepted while an
  earlier outcome is still unknown,
* never invents body position, health, motor steps or embodiment assets.

No game-authority logic lives here: the game owns the mutation ledger, commit
ordering and epoch fencing.  This module only normalizes what the frozen
listener already returns.

No production core initializer, database or store import.
"""

from __future__ import annotations

import math
import time
import uuid
from typing import Any, Dict, List, Optional

from core.vessel_registry import register_vessel_connector
from plugins.rift_vessel.vessel_base import (
    PerceptionCallback,
    PerceptionEvent,
    VesselActionResult,
    VesselConnectorBase,
    WorldState,
)

from .lifecycle import (
    LittleFarmLifecycle,
    command_timeout as bridge_command_timeout,
    connect_timeout as bridge_connect_timeout,
)
from .protocol import (
    MAX_TEXT_LENGTH, TERMINAL_STATUSES, ProtocolError,
    is_identifier, validate_speech,
)
from .caretaker import CaretakerTaskStepper

ENVIRONMENT = "little_farm"

#: Core-local goal verbs (like ``say``): they never touch the bridge. The
#: generic vessel beat machinery injects ``vessel_<world>_set_goal`` /
#: ``update_goal`` / ``goals`` for every world; without a handler the model's
#: goal authoring is rejected as ``unsupported_action`` every beat, the
#: snapshot never shows a current goal, and the will beat re-fires its
#: "you have no goal" correction forever. Goal state is session-scoped
#: in-memory state (the farm has no native goal concept to persist to).
GOAL_VERBS = frozenset({"set_goal", "goals", "update_goal"})

#: Alias keys a weaker model emits for the goal free-text; ``description`` is
#: canonical. Mirrors minecraft's goal contract so the beat payloads persist.
_GOAL_DESCRIPTION_KEYS = (
    "description",
    "goal",
    "goal_text",
    "objective",
    "description_text",
    "text",
)
_GOAL_MAX_CHARS = 500
_GOAL_RECENT_MAX = 5

#: Human-readable targets for the beat's affordance list, keyed by advertised
#: verb. Only verbs ``get_world_actions()`` currently serves appear.
_AFFORDANCE_TARGETS = {
    "status": "the farm status snapshot",
    "observe_region": "crop region listing (read-only)",
    "list_catalog": "the seed/economy catalog (read-only)",
    "inspect_target": "one entity or plot cell (read-only)",
    "buy_seed": "seeds from the in-game shop",
    "plant": "a seed into an empty plot cell",
    "harvest": "a mature crop",
    "sell": "harvested produce to the market",
}

#: Concrete per-verb usage lines for the action beat's verb menu. Only verbs
#: ``get_world_actions()`` currently serves are rendered (capability- and
#: mode-gated), so the model only ever sees doable actions.
_ACTION_HINTS = {
    "status": "`{p}status` to refresh this farm snapshot",
    "observe_region": (
        "`{p}observe_region` to list what is planted and growing around you "
        "(read-only)"
    ),
    "list_catalog": (
        "`{p}list_catalog` to read the authoritative seed/economy catalog with "
        "prices (read-only)"
    ),
    "inspect_target": (
        "`{p}inspect_target` to inspect one entity or plot cell closely "
        "(read-only)"
    ),
    "buy_seed": (
        "`{p}buy_seed` to buy seeds (crop_id + count) from the in-game shop — "
        "the price is charged in-game and is never an argument you pass"
    ),
    "plant": "`{p}plant` to plant a seed into an empty plot cell",
    "harvest": "`{p}harvest` to harvest a mature crop",
    "sell": (
        "`{p}sell` to sell harvested produce (item_id + count) — the price is "
        "game-authoritative"
    ),
}

#: Core verbs this world really carries out.  ``observe`` is mapped onto the
#: frozen ``observe_region`` verb.  Every other core verb (say/move/look/use/
#: attack/follow/respawn/combine) has no Little Farm consumer yet and is
#: therefore NOT advertised.
CORE_VERBS = frozenset({"status", "observe", "say"})

#: World-specific verbs, advertised only when the connected game offered the
#: matching capability in its hello.
WORLD_ACTION_VERBS = (
    "observe_region",
    "list_catalog",
    "inspect_target",
    "plant",
    "harvest",
    "buy_seed",
    "sell",
    "command_status",
)

#: Verbs that mutate the farm.  Additionally gated on the farm's current
#: mode: never advertised in Observe.
MUTATION_VERBS = frozenset({"plant", "harvest", "buy_seed", "sell"})

#: Modes in which a bridge-owned mutation is permitted.
MODES_ALLOWING_MUTATION = frozenset({"Assist", "Autonomous"})

#: Bridge-side economy safety bounds.  These are policy limits, NOT a claim
#: that the game itself caps transactions at 1000 or paginates at 128.
MIN_TX_COUNT = 1
MAX_TX_COUNT = 1000
MAX_CATALOG_LIMIT = 128
#: 2**53 - mirrors the game-side ``_is_int`` safe integer ceiling.
_SAFE_INT_LIMIT = 9007199254740992

CONNECTOR_CAPABILITIES = {
    "perception": True,
    "interaction": True,
    "local": True,
}

_ACTION_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "observe_region": {
        "description": (
            "List Little Farm entities in a region, paginated and "
            "deterministic. Read-only."
        ),
        "required_fields": [],
        "optional_fields": ["offset", "limit", "region"],
        "security_level": "low",
    },
    "list_catalog": {
        "description": (
            "Read the authoritative seed/economy catalog with deterministic "
            "bounded pagination (optional offset/limit, limit <= 128). "
            "Read-only; legal in Observe. Prices are game-authoritative and "
            "never accepted from the caller."
        ),
        "required_fields": [],
        "optional_fields": ["offset", "limit"],
        "security_level": "low",
    },
    "buy_seed": {
        "description": (
            "Buy seeds for a known crop with an explicit positive count "
            "(1..1000 bridge safety bound). Price is authoritative in-game "
            "and is never an accepted argument. Pass intent_id to retry the "
            "same logical purchase."
        ),
        "required_fields": ["crop_id", "count"],
        "optional_fields": ["intent_id"],
        "security_level": "medium",
    },
    "sell": {
        "description": (
            "Sell an item with an explicit positive count (1..1000 bridge "
            "safety bound; no whole-stack clipping). Price is authoritative "
            "in-game and is never an accepted argument. Pass intent_id to "
            "retry the same logical sale."
        ),
        "required_fields": ["item_id", "count"],
        "optional_fields": ["intent_id"],
        "security_level": "medium",
    },
    "inspect_target": {
        "description": (
            "Inspect one target by typed namespace: kind 'plant' with id, or "
            "kind 'grid_crop' with cell [x, z]."
        ),
        "required_fields": ["kind"],
        "optional_fields": ["id", "cell"],
        "security_level": "low",
    },
    "plant": {
        "description": (
            "Plant a known crop through the game's own CropField freeform "
            "request. Commits only on the game's final outcome. Pass "
            "intent_id to retry the same logical planting."
        ),
        "required_fields": ["crop_id", "x", "z"],
        "optional_fields": ["intent_id"],
        "security_level": "medium",
    },
    "harvest": {
        "description": (
            "Harvest a mature target: kind 'plant' with id, or kind "
            "'grid_crop' with cell [x, z]. Pass intent_id to retry the same "
            "logical harvest."
        ),
        "required_fields": ["kind"],
        "optional_fields": ["id", "cell", "intent_id"],
        "security_level": "medium",
    },
    "command_status": {
        "description": (
            "Look up a bridge intent by id (known/pending/terminal/unknown). "
            "Read-only; the argument is the lookup target, not a transport id."
        ),
        "required_fields": ["intent_id"],
        "optional_fields": [],
        "security_level": "low",
    },
}


def _normalize_verb(action: str) -> Optional[str]:
    """Map a Vessel core verb onto a frozen bridge verb, or ``None``."""
    if not isinstance(action, str) or not action:
        return None
    if action == "say":
        # LOCAL core verb: text-only speech, never a game command.
        return "say"
    if action == "observe":
        return "observe_region"
    if action in GOAL_VERBS:
        # Core-local goal verbs never reach the bridge.
        return action
    if action == "status" or action in WORLD_ACTION_VERBS:
        return action
    return None


def _is_safe_int(value: Any) -> bool:
    """Mirror the game's ``_is_int``: an int, or a finite integral float in
    +/-2**53. Bool is refused (Python bools are ints, Godot bools are not
    ``TYPE_INT``), as are fractions, non-finite values and unsafe integers
    that a JSON round-trip could not preserve exactly.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return abs(value) <= _SAFE_INT_LIMIT
    if isinstance(value, float):
        return (
            math.isfinite(value)
            and value == math.floor(value)
            and abs(value) <= float(_SAFE_INT_LIMIT)
        )
    return False


def _validated_count(args: Dict[str, Any], id_field: str) -> Optional[Dict[str, Any]]:
    """Validate and normalize one economy mutation's gameplay args.

    Returns a *new* dict with exactly the accepted gameplay fields (plus an
    optional transport ``intent_id``), or ``None`` when the payload is
    unsafe. ``intent_id`` is kept out of the forwarded gameplay args; the
    generic ``_mutate`` pops it and uses it only as transport identity.
    """
    allowed = {id_field, "count", "intent_id"}
    if set(args) - allowed:
        return None
    identifier = args.get(id_field)
    if not isinstance(identifier, str) or not identifier:
        return None
    if "count" not in args:
        return None
    count = args["count"]
    if not _is_safe_int(count):
        return None
    count = int(count)
    if count < MIN_TX_COUNT or count > MAX_TX_COUNT:
        return None
    clean = {id_field: identifier, "count": count}
    if "intent_id" in args:
        clean["intent_id"] = args["intent_id"]
    return clean


def _validated_pagination(args: Dict[str, Any]) -> Optional[Dict[str, int]]:
    """Validate list_catalog args; return deterministic bounded pagination.

    An empty payload is legal (the game applies its own defaults). Unknown
    keys - including any caller-supplied price - are refused locally.
    """
    allowed = {"offset", "limit"}
    if set(args) - allowed:
        return None
    clean: Dict[str, int] = {}
    for key in ("offset", "limit"):
        if key in args:
            value = args[key]
            if not _is_safe_int(value):
                return None
            clean[key] = int(value)
    if "offset" in clean and clean["offset"] < 0:
        return None
    if "limit" in clean and not (1 <= clean["limit"] <= MAX_CATALOG_LIMIT):
        return None
    return clean


def _to_action_result(result: Dict[str, Any]) -> VesselActionResult:
    """Normalize one listener result, preserving the bridge envelope.

    The envelope is copied into ``data['bridge']`` so a caller that got
    ``unknown`` can still reconcile the logical intent (intent_id, session,
    world epoch, attempt) instead of re-issuing a blind mutation.
    """
    status = result.get("status")
    ok = status == "committed" and result.get("ok") is True
    detail = result.get("detail") or status or "unknown"
    raw = result.get("data")
    data = dict(raw) if isinstance(raw, dict) else {}
    bridge = {
        "intent_id": result.get("intent_id"),
        "session_id": result.get("session_id"),
        "world_epoch": result.get("world_epoch"),
        "attempt_id": result.get("attempt_id"),
        "status": status,
    }
    existing = data.get("bridge")
    if isinstance(existing, dict):
        merged = dict(existing)
        merged.update({k: v for k, v in bridge.items() if v is not None})
        bridge = merged
    data["bridge"] = bridge
    return VesselActionResult(
        ok=bool(ok),
        detail=str(detail),
        data=data,
    )


try:
    from core.karada_transport import KaradaTransport as _KaradaTransportBase
except Exception:  # guarded: test isolation / reduced installs
    _KaradaTransportBase = object


def _url_to_audio(url: Any) -> Optional[tuple]:
    """Return (path, explicit_port) of a same-loopback tts-play url."""
    from urllib.parse import urlsplit
    if not isinstance(url, str) or not url or len(url) > 2048:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme:
        if parts.scheme not in ("http", "https"):
            return None
        if (parts.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
            return None
    if parts.query or parts.fragment:
        return None
    path = parts.path
    if (not path.startswith("/") or path.startswith("//") or "\\" in path
            or len(path) > 512 or any(ord(c) < 32 for c in path)):
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    return path, port


def _url_to_audio_path(url: Any) -> Optional[str]:
    """Backward-compatible path-only view of _url_to_audio."""
    pair = _url_to_audio(url)
    return pair[0] if pair is not None else None


class LittleFarmSpeechTransport(_KaradaTransportBase):
    """Karada transport registered only while a Little Farm game is connected.

    Mirrors RiftKaradaTransport's shape, but ``tts-play`` becomes exactly ONE
    validated speech frame on the game socket (never a ``karada`` wrapper).
    """

    def __init__(self, on_audio) -> None:
        self._on_audio = on_audio
        self.sent = 0
        self.dropped = 0

    async def _forward(self, kind: str, payload: Dict[str, Any]) -> None:
        if kind != "audio":
            return
        if await self._on_audio(payload):
            self.sent += 1
        else:
            self.dropped += 1

    async def broadcast_animation(self, payload: Dict[str, Any]) -> None:
        return None

    async def broadcast_audio(self, payload: Dict[str, Any]) -> None:
        await self._forward("audio", payload)

    async def broadcast_face(self, payload: Dict[str, Any]) -> None:
        return None

    async def broadcast_model(self, payload: Dict[str, Any]) -> None:
        return None

    async def broadcast_expression(self, payload: Dict[str, Any]) -> None:
        return None

    async def broadcast_presence(self, payload: Dict[str, Any]) -> None:
        return None

    async def send_to_session(self, session_id: str, payload: Dict[str, Any]) -> None:
        return None

    async def preload_asset(self, session_id, payload) -> None:
        return None

    def get_connected_sessions(self) -> List[str]:
        return ["little_farm"]


class LittleFarmConnector(VesselConnectorBase):
    """Rift Vessel connector for one Little Farm world."""

    display_name = "Little Farm"
    core_verbs = CORE_VERBS
    core_verb_descriptions = {
        "status": (
            "Read the authoritative Little Farm snapshot: resources, clock, "
            "counts, capabilities and pending mutations. Read-only."
        ),
        "observe": (
            "List Little Farm entities in a region (maps to observe_region). "
            "Read-only."
        ),
        "say": (
            "Speak one LOCAL line in Little Farm as a text-only speech frame. "
            "Presentation only; no game command, no mutation."
        ),
    }
    uses_idle_beat = False
    explores = False
    remembers_chat = False

    def __init__(self) -> None:
        self._lifecycle = LittleFarmLifecycle.instance()
        self._on_event: Optional[PerceptionCallback] = None
        self._session: Optional[Dict[str, Any]] = None
        self._capabilities: List[str] = []
        self._connected: bool = False
        self._connect_settings: Dict[str, Any] = {}
        self.last_error: Optional[str] = None
        #: Last authoritative ``ready`` flag; ``None`` = not yet observed.
        self._ready: Optional[bool] = None
        #: Last authoritative ``mode`` (Off/Observe/Assist/Autonomous).
        self._mode: Optional[str] = None
        #: Mutations whose outcome is still unknown, keyed by intent_id.
        self._unknown_mutations: Dict[str, Dict[str, Any]] = {}
        self._caretaker = CaretakerTaskStepper(self)
        # text -> monotonic timestamp; dedups one spoken line across paths
        self._speech_recent: Dict[str, float] = {}
        self._karada_transport = None
        self._karada_last_error: Optional[str] = None
        # Session-scoped self-authored goal (core-local verbs, never bridged).
        self._goal_active: Optional[Dict[str, Any]] = None
        self._goal_recent: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    # Connection state
    # ------------------------------------------------------------------
    @property
    def is_connected(self) -> bool:
        """True only while the attached game session is live.

        A bound listener with no game hello is NOT a connection: ``ready``
        only means the socket is accepting.  The live listener session must
        exist and still match the session this connector attached to.
        """
        if not self._connected or not self._lifecycle.is_running:
            return False
        session = getattr(self._lifecycle.listener, "session", None)
        if not session:
            return False
        attached = self._session or {}
        return (
            session.get("session_id") == attached.get("session_id")
            and session.get("world_epoch") == attached.get("world_epoch")
            and session.get("world_id") == attached.get("world_id")
        )

    @property
    def capabilities(self) -> List[str]:
        return list(self._capabilities)

    @property
    def unresolved_mutations(self) -> List[str]:
        return sorted(self._unknown_mutations)

    async def connect(
        self,
        settings: Dict[str, Any],
        on_event: PerceptionCallback,
    ) -> bool:
        """Attach to the already-listening bridge listener and its session.

        The game connects TO Synth, so the listener is started by the optional
        sub-plugin before this call.  A missing listener is a precise,
        valueless failure - never an invented connection.
        """
        self.last_error = None
        self._connect_settings = dict(settings or {})
        self._on_event = on_event

        listener = self._lifecycle.listener
        if listener is None or not listener.ready:
            self.last_error = (
                "little_farm bridge listener is not running; enable "
                "LITTLE_FARM_BRIDGE_ENABLED and set LITTLE_FARM_BRIDGE_TOKEN"
            )
            return False

        timeout = self._connect_settings.get("connect_timeout")
        if timeout in (None, ""):
            timeout = bridge_connect_timeout()
        try:
            timeout = float(timeout)
        except (TypeError, ValueError):
            timeout = bridge_connect_timeout()

        session = await self._lifecycle.wait_for_session(timeout)
        if session is None:
            self.last_error = (
                "no Little Farm game has connected to the bridge listener"
            )
            return False

        self._session = session
        self._capabilities = [str(c) for c in (session.get("capabilities") or [])]
        self._connected = True
        self._install_karada_transport()
        self._ready = None
        self._mode = None
        self._unknown_mutations.clear()
        # Best-effort authoritative readiness/mode snapshot.  A failure here
        # hides the world verbs (fail closed) but does not fail the attach.
        snapshot = await self._command("status", {})
        if (
            isinstance(snapshot, dict)
            and snapshot.get("status") == "committed"
            and snapshot.get("ok") is True
        ):
            data = (
                snapshot.get("data")
                if isinstance(snapshot.get("data"), dict)
                else {}
            )
            self._ready = bool(data.get("ready"))
            self._mode = data.get("mode")
        await self._emit(
            PerceptionEvent(
                environment=ENVIRONMENT,
                event_type="status",
                summary="Little Farm bridge attached to world '%s'"
                % session.get("world_id"),
                data={
                    "world_id": session.get("world_id"),
                    "world_epoch": session.get("world_epoch"),
                    "game_build": session.get("game_build"),
                    "capabilities": list(self._capabilities),
                },
            )
        )
        return True

    async def disconnect(self) -> None:
        """Detach this connector. The sub-plugin owns listener shutdown."""
        self._uninstall_karada_transport()
        self._connected = False
        self._session = None
        self._capabilities = []
        self._on_event = None
        self.last_error = None
        self._ready = None
        self._mode = None
        self._unknown_mutations.clear()
        self._caretaker.clear()

    async def server_reachable(self) -> bool:
        """Whether the bridge endpoint is accepting connections."""
        listener = self._lifecycle.listener
        return listener is not None and listener.ready

    # ------------------------------------------------------------------
    # Perception
    # ------------------------------------------------------------------
    async def _emit(self, event: PerceptionEvent) -> None:
        callback = self._on_event
        if callback is None:
            return
        try:
            await callback(event)
        except Exception as exc:  # pragma: no cover - defensive boundary
            self.last_error = "perception callback failed: %s" % exc

    # ------------------------------------------------------------------
    # Action + observation
    # ------------------------------------------------------------------
    def _mode_allows_mutation(self) -> bool:
        return isinstance(self._mode, str) and self._mode in MODES_ALLOWING_MUTATION

    def possible_actions(self) -> List[str]:
        actions = ["status", "observe_region"]
        for verb in WORLD_ACTION_VERBS:
            if verb not in self._capabilities:
                continue
            if verb in MUTATION_VERBS and not self._mode_allows_mutation():
                continue
            actions.append(verb)
        return actions

    def get_world_actions(self) -> Dict[str, Dict[str, Any]]:
        """World verbs gated on game capabilities AND current ready/mode."""
        if self._ready is not True:
            # Readiness unknown or false: advertise nothing rather than
            # promise verbs the farm cannot currently serve.
            return {}
        caps = set(self._capabilities)
        allow_mutation = self._mode_allows_mutation()
        actions: Dict[str, Dict[str, Any]] = {}
        for verb, schema in _ACTION_SCHEMAS.items():
            if verb not in caps:
                continue
            if verb in MUTATION_VERBS and not allow_mutation:
                continue
            actions[verb] = dict(schema)
        return actions

    @staticmethod
    def _goal_description(payload: Dict[str, Any]) -> str:
        """Free-text goal from the canonical key or a known alias key."""
        if not isinstance(payload, dict):
            return ""
        for key in _GOAL_DESCRIPTION_KEYS:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                return text[:_GOAL_MAX_CHARS]
        return ""

    def _act_goal(
        self,
        action: str,
        payload: Dict[str, Any],
    ) -> VesselActionResult:
        """Session-scoped goal verbs: set_goal / update_goal / goals.

        Purely local bookkeeping so the generic vessel beat sees a persistent
        ``current_goal`` in the world snapshot instead of re-firing its
        "you have no goal" correction every beat. Nothing here is sent to the
        game; the farm's own work still runs through the advertised verbs and
        the caretaker policy.
        """
        if action == "goals":
            return VesselActionResult(
                ok=True,
                detail="listed goals",
                data={
                    "current_goal": self._goal_active,
                    "recent_goals": list(self._goal_recent),
                },
            )

        if action == "update_goal":
            if not isinstance(self._goal_active, dict):
                return VesselActionResult(ok=False, detail="no_active_goal")
            note = payload.get("note") if isinstance(payload.get("note"), str) else ""
            status = payload.get("status") if isinstance(payload.get("status"), str) else None
            if status in ("completed", "dropped", "abandoned"):
                if status != "dropped":
                    self._goal_active["status"] = "completed"
                self._goal_recent.insert(0, dict(self._goal_active))
                del self._goal_recent[_GOAL_RECENT_MAX:]
                self._goal_active = None
                return VesselActionResult(ok=True, detail="goal closed")
            if isinstance(note, str) and note.strip():
                self._goal_active["note"] = note.strip()[:1000]
            if payload.get("advance") is True:
                self._goal_active["advance"] = True
            return VesselActionResult(ok=True, detail="goal updated")

        # set_goal — free-text objective, aliases honoured so a mis-keyed
        # payload still persists instead of silently no-op'ing.
        description = self._goal_description(payload)
        if not description:
            return VesselActionResult(
                ok=False, detail="set_goal requires a free-text description"
            )
        rationale = payload.get("rationale") if isinstance(payload.get("rationale"), str) else ""
        goal = {
            "description": description,
            "note": rationale.strip()[:1000],
            "game": ENVIRONMENT,
        }
        if isinstance(self._goal_active, dict):
            self._goal_recent.insert(0, dict(self._goal_active))
            del self._goal_recent[_GOAL_RECENT_MAX:]
        self._goal_active = goal
        return VesselActionResult(
            ok=True, detail="goal set", data={"current_goal": goal}
        )

    async def act(
        self,
        action: str,
        payload: Dict[str, Any],
    ) -> VesselActionResult:
        verb = _normalize_verb(action)
        if verb is None:
            return VesselActionResult(
                ok=False, detail="unsupported_action: %s" % action
            )
        if not self.is_connected:
            return VesselActionResult(ok=False, detail="not_connected")
        args = dict(payload) if isinstance(payload, dict) else {}

        if verb in GOAL_VERBS:
            return self._act_goal(action, args)
        if verb == "say":
            spoken = await self.emit_speech(args.get("text"))
            if spoken:
                return VesselActionResult(ok=True, detail="spoken")
            if getattr(self, "_speech_last", "") == "deduplicated":
                return VesselActionResult(ok=False, detail="speech_deduplicated")
            return VesselActionResult(ok=False, detail="speech_dropped")

        if verb == "command_status":
            # ``intent_id`` here is the LOOKUP TARGET, never a transport id.
            target = args.get("intent_id")
            if not isinstance(target, str) or not target:
                return VesselActionResult(
                    ok=False, detail="command_status requires intent_id"
                )
            result = await self._command(verb, {"intent_id": target})
            if result is None:
                return VesselActionResult(ok=False, detail="not_connected")
            self._reconcile_unknown(target, result)
            return _to_action_result(result)

        if verb == "list_catalog":
            page = _validated_pagination(args)
            if page is None:
                return VesselActionResult(
                    ok=False, detail="invalid_catalog_args"
                )
            result = await self._command(verb, page)
            if result is None:
                return VesselActionResult(ok=False, detail="not_connected")
            return _to_action_result(result)

        if verb in MUTATION_VERBS:
            if verb in ("buy_seed", "sell"):
                id_field = "crop_id" if verb == "buy_seed" else "item_id"
                clean = _validated_count(args, id_field)
                if clean is None:
                    return VesselActionResult(
                        ok=False, detail="invalid_%s_args" % verb
                    )
                args = clean
            return await self._mutate(verb, args)

        result = await self._command(verb, args)
        if result is None:
            return VesselActionResult(ok=False, detail="not_connected")
        return _to_action_result(result)

    async def _mutate(self, verb: str, args: Dict[str, Any]) -> VesselActionResult:
        """Run one logical mutation with a stable, explicit identity."""
        intent_id = args.pop("intent_id", None)
        if intent_id is not None and not is_identifier(intent_id):
            return VesselActionResult(ok=False, detail="invalid intent_id")
        busy = ",".join(sorted(self._unknown_mutations))
        if intent_id is None:
            if busy:
                # A blind retry while an outcome is unknown: never mint a new
                # mutation identity for it.
                return VesselActionResult(
                    ok=False, detail="mutation_busy: unresolved intent(s) " + busy
                )
            intent_id = uuid.uuid4().hex
        elif busy and intent_id not in self._unknown_mutations:
            return VesselActionResult(
                ok=False, detail="mutation_busy: unresolved intent(s) " + busy
            )
        result = await self._command(verb, args, intent_id=intent_id)
        if result is None:
            return VesselActionResult(ok=False, detail="not_connected")
        outcome = _to_action_result(result)
        if result.get("status") == "unknown":
            self._unknown_mutations[intent_id] = {
                "verb": verb,
                "session_id": result.get("session_id"),
                "world_epoch": result.get("world_epoch"),
            }
        else:
            self._unknown_mutations.pop(intent_id, None)
        return outcome

    def _reconcile_unknown(self, target: str, result: Dict[str, Any]) -> None:
        """Drop an unknown mutation once ``command_status`` resolves it."""
        if target not in self._unknown_mutations:
            return
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        # The QUERY completing/refusing is not evidence of the target's outcome.
        if result.get("status") != "committed" or result.get("ok") is not True:
            return
        if data.get("known") is not True or data.get("settled") is not True:
            return
        if data.get("intent_id") != target or data.get("status") not in TERMINAL_STATUSES:
            return
        original = self._unknown_mutations[target]
        for key in ("session_id", "world_epoch"):
            if original.get(key) is not None and result.get(key) != original[key]:
                return
        self._unknown_mutations.pop(target, None)

    async def _command(
        self,
        verb: str,
        args: Dict[str, Any],
        intent_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        listener = self._lifecycle.listener
        if listener is None or not listener.ready or not self._connected:
            return None
        if timeout is None:
            timeout = bridge_command_timeout()
        try:
            return await listener.command(
                verb, args, intent_id=intent_id, timeout=timeout
            )
        except Exception as exc:  # pragma: no cover - defensive boundary
            attached = self._session or {}
            return {
                "type": "command_result",
                "intent_id": intent_id,
                "session_id": attached.get("session_id"),
                "world_epoch": attached.get("world_epoch"),
                "attempt_id": None,  # A failed transport call cannot attest one.
                "status": "unknown",
                "ok": False,
                "detail": "bridge_error: %s" % exc,
                "data": {},
            }

    @staticmethod
    def _farm_lines(data: Dict[str, Any], caretaker_md: Any) -> List[str]:
        """Render the status snapshot as beat snapshot lines (farm vocabulary).

        Replaces the generic Minecraft body lines (health/position/blocks):
        the farm has coins, an inventory, a day clock and plot counts instead.
        """
        res = data.get("resources") if isinstance(data.get("resources"), dict) else {}
        clock = data.get("clock") if isinstance(data.get("clock"), dict) else {}
        counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
        inventory = res.get("inventory") if isinstance(res.get("inventory"), dict) else {}
        items = [
            f"{key} x{int(value)}"
            for key, value in sorted(inventory.items())
            if isinstance(value, (int, float)) and int(value) > 0
        ]
        seconds = clock.get("seconds_into_day")
        try:
            total = int(float(seconds))
            hhmm = f"{total // 3600:02d}:{(total % 3600) // 60:02d}"
        except (TypeError, ValueError):
            hhmm = "?"
        paused = " (paused)" if bool(clock.get("paused")) else ""
        lines = [
            f"- Farm mode: {data.get('mode') or '?'} — the game is "
            f"{'ready' if bool(data.get('ready')) else 'NOT ready'}",
            f"- Coins: {res.get('coins', '?')} · Mana: {res.get('mana', '?')} "
            f"(earned {res.get('mana_earned', '?')})",
            f"- Inventory: {', '.join(items) if items else 'empty'}",
            f"- Farm: {counts.get('plants', 0)} planted crops, "
            f"{counts.get('grid_crops', 0)} grid crops, {counts.get('objects', 0)} "
            f"objects, {counts.get('animals', 0)} animals",
            f"- Clock: day {clock.get('day', '?')}, {hhmm}{paused}",
        ]
        if isinstance(caretaker_md, dict):
            state_txt = "armed" if bool(caretaker_md.get("armed")) else "idle"
            lines.append(f"- Caretaker policy: {state_txt}")
        pending = data.get("pending_mutations")
        try:
            if int(pending) > 0:
                lines.append(f"- Pending game mutations: {int(pending)}")
        except (TypeError, ValueError):
            pass
        return lines

    def _action_hint_lines(self) -> List[str]:
        """Beat verb-menu lines for the verbs this connector currently serves."""
        prefix = f"vessel_{ENVIRONMENT}_"
        hints: List[str] = []
        for verb in self.get_world_actions():
            sentence = _ACTION_HINTS.get(verb)
            if sentence:
                hints.append(f"- {sentence.format(p=prefix)}")
        mutation_served = any(
            verb in MUTATION_VERBS for verb in self.get_world_actions()
        )
        if not mutation_served:
            hints.append(
                "- The farm is in Observe mode: only read verbs are served "
                "right now; a human switches the mode in the game's bridge "
                "panel, and mutations stay refused until then."
            )
        return hints

    def _goal_extra(self) -> Dict[str, Any]:
        """Beat-visible goal fields for the world snapshot."""
        extra: Dict[str, Any] = {}
        active = getattr(self, "_goal_active", None)
        if isinstance(active, dict) and active.get("description"):
            extra["current_goal"] = active
        recent = getattr(self, "_goal_recent", None)
        if isinstance(recent, list) and recent:
            extra["recent_goals"] = list(recent)
        return extra

    async def get_world_state(self) -> Optional[WorldState]:
        """Map a real ``status`` snapshot onto a :class:`WorldState`.

        Never invents body position or health: both stay ``None``.  A
        non-committed snapshot yields a state flagged not-ready rather than a
        fabricated one.
        """
        if not self.is_connected:
            return None
        result = await self._command("status", {})
        if result is None:
            return None
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        if result.get("status") == "committed" and result.get("ok") is True:
            self._ready = bool(data.get("ready"))
            self._mode = data.get("mode")
        else:
            self._ready = None
            self._mode = None
        state = WorldState(
            environment=ENVIRONMENT,
            possible_actions=self.possible_actions(),
        )
        state.extra.update(self._goal_extra())
        affordances = [
            {"verb": verb, "target": _AFFORDANCE_TARGETS.get(verb, verb)}
            for verb in self.get_world_actions()
        ]
        if affordances:
            state.extra["affordances"] = affordances
        # Farm-shaped beat rendering: the generic vessel beat template is
        # Minecraft-shaped (health/position/blocks); these keys switch the
        # snapshot and the action-beat verb menu to the farm's vocabulary.
        committed = (
            result.get("status") == "committed" and result.get("ok") is True
        )
        caretaker_md = state.extra.get("caretaker")
        if committed:
            state.extra["world_lines"] = self._farm_lines(data, caretaker_md)
        else:
            state.extra["world_lines"] = [
                f"- Farm bridge: not ready right now "
                f"({result.get('detail') or 'unavailable'})",
            ]
        state.extra["action_hints"] = self._action_hint_lines()
        if result.get("status") == "committed" and result.get("ok") is True:
            state.extra = {"snapshot": data}
            state.flags = {
                "ready": bool(data.get("ready")),
                "mode": data.get("mode"),
                "world_epoch": data.get("world_epoch"),
                "snapshot_seq": data.get("snapshot_seq"),
            }
        else:
            state.flags = {
                "ready": False,
                "bridge_status": result.get("detail") or "unavailable",
            }
        if self._caretaker.has_task():
            state.extra["caretaker"] = self._caretaker.status_metadata()
        return state

    # ------------------------------------------------------------------
    # Structural identity (no keyword matching)
    # ------------------------------------------------------------------
    def get_world_identity(self) -> Optional[str]:
        if self._session is None:
            return None
        world = self._session.get("world_id")
        return str(world) if world else None

    def get_in_world_name(self) -> Optional[str]:
        return None

    def describe_capabilities(self) -> Dict[str, Any]:
        return {
            "bridge": ENVIRONMENT,
            "connected": bool(self.is_connected),
            "world_id": self.get_world_identity(),
            "ready": self._ready,
            "mode": self._mode,
            "core_verbs": sorted(CORE_VERBS),
            "world_actions": sorted(self.get_world_actions()),
            "unresolved_mutations": self.unresolved_mutations,
            "caretaker": self._caretaker.status_metadata(),
            "listener_running": bool(self._lifecycle.is_running),
            "bound_port": self._lifecycle.bound_port,
        }

    # ------------------------------------------------------------------
    # Explicitly-absent embodiment
    # ------------------------------------------------------------------
    async def motor_step(self, goal: "Dict[str, Any] | None") -> Dict[str, Any]:
        """Prompt-less motorics are not implemented in this slice."""
        return {"acted": False, "reason": "no_motorics"}

    async def get_embodiment_assets(self, wanted_animations=None):
        return None

    def teardown(self) -> None:
        """Detach only. Listener shutdown belongs to the sub-plugin."""
        self._connected = False
        self._session = None
        self._capabilities = []
        self._on_event = None
        self._ready = None
        self._mode = None
        self._unknown_mutations.clear()
        self._caretaker.clear()


    # ------------------------------------------------------------------
    # T6: connector-bound typed caretaker task stepper (additive, local only)
    # ------------------------------------------------------------------
    def caretaker(self) -> "CaretakerTaskStepper":
        """Return the local connector-bound stepper (never a remote verb)."""
        return self._caretaker

    def caretaker_create(self, task_id, steps) -> Dict[str, Any]:
        return self._caretaker.create(task_id, steps)

    async def caretaker_advance(self) -> Dict[str, Any]:
        return await self._caretaker.advance()

    def caretaker_cancel(self, reason: str = "local_cancel") -> Dict[str, Any]:
        return self._caretaker.cancel(reason)

    def caretaker_preempt(self, reason: str = "conversation_preemption") -> Dict[str, Any]:
        return self._caretaker.preempt(reason)

    def caretaker_status(self) -> Dict[str, Any]:
        return self._caretaker.status()

    def caretaker_clear(self) -> Dict[str, Any]:
        return self._caretaker.clear()

    # ------------------------------------------------------------------
    # T7 speech push (one-way; presentation only)
    # ------------------------------------------------------------------
    def _karada_server(self):
        """Lazy, guarded lookup of the Karada transport registry."""
        try:
            from core import animation_handler
        except Exception as exc:
            self._karada_last_error = "animation_handler unavailable: %s" % type(exc).__name__
            return None
        for attr in ("karada_state_server", "get_karada_state_server", "KaradaStateServer"):
            obj = getattr(animation_handler, attr, None)
            if obj is None:
                continue
            if isinstance(obj, type):
                factory = getattr(obj, "instance", None)
                if not callable(factory):
                    continue
                obj = factory()
            elif callable(obj):
                try:
                    obj = obj()
                except Exception as exc:
                    self._karada_last_error = "server accessor failed: %s" % type(exc).__name__
                    continue
            if hasattr(obj, "add_transport") or hasattr(obj, "register_transport"):
                return obj
        return None

    def _install_karada_transport(self):
        """Register while a Little Farm session is live; idempotent."""
        if self._karada_transport is not None or not self.is_connected:
            return self._karada_transport
        server = self._karada_server()
        if server is None:
            return None
        add = getattr(server, "add_transport", None) or getattr(server, "register_transport", None)
        remove = getattr(server, "remove_transport", None) or getattr(server, "unregister_transport", None)
        if not callable(add) or not callable(remove):
            self._karada_last_error = "Karada server has no transport registry"
            return None
        transport = LittleFarmSpeechTransport(self._on_karada_audio)
        try:
            add(transport)
        except Exception as exc:
            self._karada_last_error = "transport registration failed: %s" % type(exc).__name__
            return None
        self._karada_transport = (server, transport, remove)
        return transport

    def _uninstall_karada_transport(self) -> None:
        entry = self._karada_transport
        self._karada_transport = None
        if entry is None:
            return
        _, transport, remove = entry
        try:
            remove(transport)
        except Exception as exc:
            self._karada_last_error = "transport removal failed: %s" % type(exc).__name__

    async def _on_karada_audio(self, payload: Dict[str, Any]) -> bool:
        if not isinstance(payload, dict) or payload.get("type") != "tts-play":
            return False
        caption = payload.get("text")
        if not isinstance(caption, str):
            return False
        return await self.emit_speech(
            caption,
            url=payload.get("url"),
            duration_s=payload.get("audio_duration_s"),
            lipsync=payload.get("lipsync"),
        )

    async def emit_speech(self, text, *, url=None, duration_s=None, lipsync=None) -> bool:
        """Emit exactly one speech frame; dedup across Karada and local say."""
        if not isinstance(text, str):
            return False
        text = text.strip()
        key = " ".join(text.split()).casefold()
        if not key or len(text) > MAX_TEXT_LENGTH:
            return False
        now = time.monotonic()
        prior = self._speech_recent.get(key)
        if prior is not None and now - prior < 8.0:
            self._speech_last = "deduplicated"
            return False
        if len(self._speech_recent) >= 256:
            for old_key, stamp in list(self._speech_recent.items()):
                if now - stamp >= 8.0:
                    self._speech_recent.pop(old_key, None)
        if not self.is_connected:
            return False
        listener = self._lifecycle.listener
        session = getattr(listener, "session", None) if listener is not None else None
        if not session:
            return False
        audio: Dict[str, Any] = {}
        if url is not None:
            audio_info = _url_to_audio(url)
            if audio_info is None:
                return False
            path, port = audio_info
            audio["path"] = path
            if port is not None:
                audio["port"] = port
            if duration_s is not None:
                if (isinstance(duration_s, bool) or not isinstance(duration_s, (int, float))
                        or not math.isfinite(float(duration_s)) or float(duration_s) < 0.0):
                    return False
                audio["duration_s"] = float(duration_s)
            if lipsync is not None:
                if not isinstance(lipsync, dict):
                    return False
                audio["lipsync"] = dict(lipsync)
        try:
            frame = {
                "type": "speech", "protocol": 1,
                "session_id": session["session_id"],
                "world_epoch": session["world_epoch"],
                "speech_id": uuid.uuid4().hex,
                "text": text,
            }
            if audio:
                frame["audio"] = audio
            validate_speech(frame)
        except (ProtocolError, KeyError, TypeError, ValueError):
            return False
        notify = getattr(listener, "notify_speech", None)
        if not callable(notify):
            return False
        ok = bool(await notify(frame))
        if ok:
            self._speech_recent[key] = now
        return ok


CONNECTOR_CLASS = LittleFarmConnector

register_vessel_connector(
    ENVIRONMENT,
    __name__,
    capabilities=dict(CONNECTOR_CAPABILITIES),
    label="Little Farm",
)
