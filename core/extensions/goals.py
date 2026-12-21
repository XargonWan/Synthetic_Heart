"""What she wants to do in a world, kept by the Core's Goals plugin (capability ``goals.manage``).

The Goals plugin is the Core's store of the aims the synth sets herself, in her own words; the
Rift Vessel requires it (:func:`core.core_initializer.register_plugin_requirements`). A
connector that lives in an extension needs the same aims (the idle beat starts from the one she
has), so the Goals plugin exposes them here instead of each adapter keeping a store of its own.
The calls are the single operations of ``plugins/goals/goals.py``:

======================  ===========================================================
``goals.active``        the aim she has now, or ``None``
``goals.list``          her recent aims, newest first, any status
``goals.add``           adopt a new aim (with its steps, if she has them); the
                        previous one of that world is let go
``goals.note``          how it is going, in her words
``goals.complete``      it is done
``goals.abandon``       she lost interest
``goals.retarget``      re-aim where the body heads (a coordinate, a block, an entity)
``goals.add_step``      add a step to the plan (at the end, or at a position)
``goals.complete_step`` the current step is done; completing the last one completes
                        the goal
``goals.remove_step``   drop a step that is not done yet
``goals.set_plan``      replace the whole plan (the pointer goes back to the first step)
``goals.set_step``      move the pointer to a step
======================  ===========================================================

An answer is ``{"status": "ok", "goal": {...}}`` (the goal as it is now) or ``{"status":
"error", "message": ...}``: an ordinary refusal (no active goal, a step out of range) is an
answer, not an error of the call.

An aim belongs to a **connector the extension declared** (``[[provides.vessels]]``): the scope
is fixed to ``vessel / <connector> / <world>``, the one the in-tree adapters always used, so
the aims already stored for RetroXR and Minecraft are the ones an extension finds. The
extension never picks another scope, and no goal outside its connectors can be read or written.
"""

from __future__ import annotations

from typing import Any, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param
from core.extensions.vessels import _owned

CAP_GOALS = "goals.manage"
#: The scope level every adapter's aims have always been filed under.
SCOPE = "vessel"
MAX_STEPS = 30
MAX_LIST = 50


class GoalsPort(Protocol):
    """The Goals plugin, as far as an extension may use it. Every call is scoped to
    ``vessel / game / world`` by the caller."""

    async def call(
        self, operation: str, game: str, world: str, **fields: Any
    ) -> Any: ...


class CoreGoalsPort:
    """``GoalsPort`` backed by the Goals plugin; unavailable while that plugin is off."""

    OPERATIONS = frozenset(
        {
            "get_active_goal",
            "list_recent_goals",
            "add_goal",
            "add_note",
            "complete_goal",
            "abandon_goal",
            "retarget",
            "add_step",
            "complete_step",
            "remove_step",
            "set_plan",
            "set_step",
        }
    )

    @staticmethod
    def _store() -> Any:
        import importlib

        from core.core_initializer import PLUGIN_REGISTRY

        if "goals" not in PLUGIN_REGISTRY:
            raise RpcError(ErrorCode.UNAVAILABLE, "the Goals plugin is switched off")
        # ``plugins/goals/__init__.py`` swaps the package for the module in ``sys.modules``.
        return importlib.import_module("plugins.goals.goals")

    async def call(self, operation: str, game: str, world: str, **fields: Any) -> Any:
        if operation not in self.OPERATIONS:
            raise RpcError(
                ErrorCode.METHOD_NOT_FOUND, f"no goal operation {operation!r}"
            )
        function = getattr(self._store(), operation)
        return await function(scope=SCOPE, game=game, world=world, **fields)


def _given(args: dict[str, Any], *names: str) -> dict[str, Any]:
    """The optional arguments the extension actually sent, as keyword arguments."""
    return {n: args[n] for n in names if args.get(n) is not None}


def register_goals_api(gateway: Gateway, port: GoalsPort) -> None:
    """Register the ``goals.*`` methods on the gateway."""

    def scope(ctx: CallContext, args: dict[str, Any]) -> tuple[str, str]:
        name = args["name"]
        if name not in _owned(ctx.session):
            gateway.record(ctx.extension_id, "goals", "denied", name)
            raise RpcError(
                ErrorCode.PERMISSION_DENIED,
                f"{name!r} is not a connector you declared",
            )
        return name, str(args.get("world") or "none")

    def plan(value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > MAX_STEPS:
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"steps is a list of at most {MAX_STEPS}"
            )
        return [str(v) for v in value]

    def operation(
        method: str, doc: str, params: tuple[Param, ...], function: str, *fields: str
    ) -> None:
        """A method that forwards ``fields`` to the Goals plugin's ``function``."""

        async def handle(ctx: CallContext, args: dict[str, Any]) -> Any:
            game, world = scope(ctx, args)
            extra = _given(args, *fields)
            if "steps" in extra:
                extra["steps"] = plan(extra["steps"])
            return await port.call(function, game, world, **extra)

        gateway.register(
            ApiMethod(method, CAP_GOALS, (name, world_param, *params), handle, doc)
        )

    name = Param("name", "str", max_length=40)
    world_param = Param("world", "str", required=False, max_length=64)
    optional_note = Param("note", "str", required=False, max_length=1000)

    async def active(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        game, world = scope(ctx, args)
        return {"goal": await port.call("get_active_goal", game, world)}

    gateway.register(
        ApiMethod(
            "goals.active",
            CAP_GOALS,
            (name, world_param),
            active,
            "The aim she has now in the world of a connector you declared.",
        )
    )

    async def listing(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        game, world = scope(ctx, args)
        limit = int(args.get("limit") or 10)
        goals = await port.call("list_recent_goals", game, world, limit=limit)
        return {"goals": goals}

    gateway.register(
        ApiMethod(
            "goals.list",
            CAP_GOALS,
            (
                name,
                world_param,
                Param("limit", "int", required=False, minimum=1, maximum=MAX_LIST),
            ),
            listing,
            "Her recent aims in this world, newest first, whatever their status.",
        )
    )

    operation(
        "goals.add",
        "Adopt a new aim in her own words, with its steps if she has them; the previous "
        "one of that world is let go.",
        (
            Param("description", "str", max_length=500),
            optional_note,
            Param("steps", "json", required=False),
            Param("session_id", "str", required=False, max_length=80),
            Param("destination", "json", required=False),
            Param("target_kind", "str", required=False, max_length=16),
            Param("target_name", "str", required=False, max_length=64),
        ),
        "add_goal",
        "description",
        "note",
        "steps",
        "session_id",
        "destination",
        "target_kind",
        "target_name",
    )
    operation(
        "goals.note",
        "How her aim is going, in her words.",
        (Param("note", "str", max_length=1000),),
        "add_note",
        "note",
    )
    operation(
        "goals.complete",
        "Her aim is done.",
        (optional_note,),
        "complete_goal",
        "note",
    )
    operation(
        "goals.abandon",
        "She lost interest in her aim or changed her mind.",
        (optional_note,),
        "abandon_goal",
        "note",
    )
    operation(
        "goals.retarget",
        "Re-aim where her body heads: a coordinate, or a block or entity of the world.",
        (
            Param("destination", "json", required=False),
            Param("target_kind", "str", required=False, max_length=16),
            Param("target_name", "str", required=False, max_length=64),
        ),
        "retarget",
        "destination",
        "target_kind",
        "target_name",
    )
    operation(
        "goals.add_step",
        "Add a step to her plan, at the end or at a position that is not behind her.",
        (
            Param("text", "str", max_length=300),
            Param("position", "int", required=False, minimum=0, maximum=MAX_STEPS),
        ),
        "add_step",
        "text",
        "position",
    )
    operation(
        "goals.complete_step",
        "Her current step is done; completing the last one completes the aim.",
        (optional_note,),
        "complete_step",
        "note",
    )
    operation(
        "goals.set_plan",
        "Replace her whole plan with these steps; she starts again from the first.",
        (Param("steps", "json"),),
        "set_plan",
        "steps",
    )
    operation(
        "goals.set_step",
        "Move her to a step of her plan (0-based); past the last one completes the aim.",
        (Param("index", "int", minimum=0, maximum=MAX_STEPS),),
        "set_step",
        "index",
    )
    operation(
        "goals.remove_step",
        "Drop a step of her plan that is not done yet.",
        (Param("index", "int", minimum=0, maximum=MAX_STEPS),),
        "remove_step",
        "index",
    )
