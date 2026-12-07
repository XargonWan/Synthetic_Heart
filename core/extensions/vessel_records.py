"""The bases and quests of a world, kept by the Rift Vessel (capabilities ``bases.manage`` and
``quests.manage``).

A **base** (a home, an outpost: a place she chose to build up, shelter in or respawn at) and a
**quest** (a milestone of a world's questline) are not a game's: nearly every world has them. So
the stores live in the Vessel (``plugins/rift_vessel/vessel_bases.py`` and ``vessel_quests.py``)
and a connector that lives in an extension uses them through these calls, the way it uses the
aims of the Goals component, instead of keeping tables of its own. Another world's adapter (a
future Skyrim or VRChat one) gets the same two stores for free. What a base *is in a world* (how
Minecraft builds one, which quests Minecraft has) stays the adapter's.

Bases (``bases.manage``), one operation each:

====================  =============================================================
``bases.list``        the active bases of the world, newest first
``bases.nearest``     the active base nearest a position (with its ``distance``)
``bases.set``         register a base she chose, or re-register one of the same name
``bases.update``      change a base's point, box, kind or note
``bases.abandon``     retire a base without deleting it
``bases.delete``      delete a base
====================  =============================================================

Quests (``quests.manage``):

=====================  ============================================================
``quests.register``    register the world's questline (idempotent: progress is kept)
``quests.active``      the quest she is on, or ``None``
``quests.list``        the whole questline, in order
``quests.complete``    a quest is done; the next one becomes the active one
``quests.record_kill`` kills of a kind of creature count for the active quest
``quests.evaluate``    which objectives of the active quest the given facts satisfy
=====================  ============================================================

Both belong to a **connector the extension declared** (``[[provides.vessels]]``): the scope is
fixed to ``vessel / <connector> / <world>``, the one the in-tree Minecraft adapter always used, so
what is stored already is what an extension finds. A base is changed or deleted only if it is in
the scope of the call, so an extension cannot touch another world's bases.
"""

from __future__ import annotations

from typing import Any, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param
from core.extensions.vessels import _owned

CAP_BASES = "bases.manage"
CAP_QUESTS = "quests.manage"
#: The scope level every adapter's records have always been filed under.
SCOPE = "vessel"
MAX_LIST = 200
MAX_QUESTS = 100


class RecordStore(Protocol):
    """A Vessel store, as far as an extension may use it. Every call is scoped by the caller."""

    async def call(self, store: str, operation: str, **fields: Any) -> Any: ...


class CoreRecordStore:
    """``RecordStore`` backed by the Vessel's own stores; unavailable while the Vessel is off."""

    OPERATIONS = {
        "bases": frozenset(
            {
                "list_bases",
                "get_nearest_base",
                "set_base",
                "update_base",
                "delete_base",
            }
        ),
        "quests": frozenset(
            {
                "register_quests",
                "get_active_quest",
                "list_quests",
                "complete_quest",
                "record_kill",
                "evaluate_quest_objectives",
            }
        ),
    }
    MODULES = {
        "bases": "plugins.rift_vessel.vessel_bases",
        "quests": "plugins.rift_vessel.vessel_quests",
    }

    async def call(self, store: str, operation: str, **fields: Any) -> Any:
        import importlib
        import inspect

        if operation not in self.OPERATIONS.get(store, frozenset()):
            raise RpcError(
                ErrorCode.METHOD_NOT_FOUND, f"no {store} operation {operation!r}"
            )
        from core.core_initializer import PLUGIN_REGISTRY

        if "vessel_plugin" not in PLUGIN_REGISTRY:
            raise RpcError(ErrorCode.UNAVAILABLE, "the Rift Vessel is switched off")
        function = getattr(importlib.import_module(self.MODULES[store]), operation)
        result = function(**fields)
        return await result if inspect.isawaitable(result) else result


def _given(args: dict[str, Any], *names: str) -> dict[str, Any]:
    return {n: args[n] for n in names if args.get(n) is not None}


def register_vessel_records_api(gateway: Gateway, port: RecordStore) -> None:
    """Register the ``bases.*`` and ``quests.*`` methods on the gateway."""

    def scope(ctx: CallContext, args: dict[str, Any]) -> dict[str, str]:
        connector = args["name"]
        if connector not in _owned(ctx.session):
            gateway.record(ctx.extension_id, "vessel_records", "denied", connector)
            raise RpcError(
                ErrorCode.PERMISSION_DENIED,
                f"{connector!r} is not a connector you declared",
            )
        return {
            "scope": SCOPE,
            "game": connector,
            "world": str(args.get("world") or "none"),
        }

    name = Param("name", "str", max_length=40)
    world = Param("world", "str", required=False, max_length=64)

    def register(
        method: str,
        capability: str,
        doc: str,
        params: tuple[Param, ...],
        handle: Any,
    ) -> None:
        gateway.register(
            ApiMethod(method, capability, (name, world, *params), handle, doc)
        )

    # ------------------------------------------------------------------- bases

    async def bases_list(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        found = await port.call(
            "bases",
            "list_bases",
            limit=int(args.get("limit") or 50),
            **scope(ctx, args),
        )
        return {"bases": found}

    register(
        "bases.list",
        CAP_BASES,
        "The active bases of the world of a connector you declared, newest first.",
        (Param("limit", "int", required=False, minimum=1, maximum=MAX_LIST),),
        bases_list,
    )

    async def bases_nearest(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        found = await port.call(
            "bases", "get_nearest_base", position=args["position"], **scope(ctx, args)
        )
        return {"base": found}

    register(
        "bases.nearest",
        CAP_BASES,
        "The active base nearest a position ({x, y, z}), with its distance, or none.",
        (Param("position", "object"),),
        bases_nearest,
    )

    async def bases_set(ctx: CallContext, args: dict[str, Any]) -> Any:
        return await port.call(
            "bases",
            "set_base",
            name=args["base_name"],
            **_given(args, "anchor", "box", "kind", "note", "session_id"),
            **scope(ctx, args),
        )

    register(
        "bases.set",
        CAP_BASES,
        "Register a base she chose (a point and, if built, a box), or re-register the one of "
        "the same name.",
        (
            Param("base_name", "str", max_length=120),
            Param("anchor", "object", required=False),
            Param("box", "object", required=False),
            Param("kind", "str", required=False, max_length=32),
            Param("note", "str", required=False, max_length=1000),
            Param("session_id", "str", required=False, max_length=80),
        ),
        bases_set,
    )

    async def bases_update(ctx: CallContext, args: dict[str, Any]) -> Any:
        return await port.call(
            "bases",
            "update_base",
            base_id=args["base_id"],
            **_given(args, "anchor", "box", "kind", "note"),
            **scope(ctx, args),
        )

    register(
        "bases.update",
        CAP_BASES,
        "Change the point, box, kind or note of one of the world's bases.",
        (
            Param("base_id", "int", minimum=1),
            Param("anchor", "object", required=False),
            Param("box", "object", required=False),
            Param("kind", "str", required=False, max_length=32),
            Param("note", "str", required=False, max_length=1000),
        ),
        bases_update,
    )

    async def bases_abandon(ctx: CallContext, args: dict[str, Any]) -> Any:
        return await port.call(
            "bases",
            "update_base",
            base_id=args["base_id"],
            status="abandoned",
            **scope(ctx, args),
        )

    register(
        "bases.abandon",
        CAP_BASES,
        "Retire a base without deleting it.",
        (Param("base_id", "int", minimum=1),),
        bases_abandon,
    )

    async def bases_delete(ctx: CallContext, args: dict[str, Any]) -> Any:
        return await port.call(
            "bases", "delete_base", base_id=args["base_id"], **scope(ctx, args)
        )

    register(
        "bases.delete",
        CAP_BASES,
        "Delete one of the world's bases.",
        (Param("base_id", "int", minimum=1),),
        bases_delete,
    )

    # ------------------------------------------------------------------ quests

    async def quests_register(ctx: CallContext, args: dict[str, Any]) -> Any:
        quests = args["quests"]
        if not isinstance(quests, list) or len(quests) > MAX_QUESTS:
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"quests is a list of at most {MAX_QUESTS}"
            )
        return await port.call(
            "quests", "register_quests", quests=quests, **scope(ctx, args)
        )

    register(
        "quests.register",
        CAP_QUESTS,
        "Register the world's questline; one already there is updated and keeps its progress.",
        (Param("quests", "json"),),
        quests_register,
    )

    async def quests_active(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        return {
            "quest": await port.call("quests", "get_active_quest", **scope(ctx, args))
        }

    register(
        "quests.active",
        CAP_QUESTS,
        "The quest she is on in this world, or none.",
        (),
        quests_active,
    )

    async def quests_list(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        found = await port.call(
            "quests",
            "list_quests",
            limit=int(args.get("limit") or 100),
            **scope(ctx, args),
        )
        return {"quests": found}

    register(
        "quests.list",
        CAP_QUESTS,
        "The world's whole questline, in order.",
        (Param("limit", "int", required=False, minimum=1, maximum=500),),
        quests_list,
    )

    async def quests_complete(ctx: CallContext, args: dict[str, Any]) -> Any:
        return await port.call(
            "quests", "complete_quest", quest_id=args["quest_id"], **scope(ctx, args)
        )

    register(
        "quests.complete",
        CAP_QUESTS,
        "A quest is done; the next locked one becomes the active one.",
        (Param("quest_id", "str", max_length=80),),
        quests_complete,
    )

    async def quests_record_kill(ctx: CallContext, args: dict[str, Any]) -> Any:
        return await port.call(
            "quests",
            "record_kill",
            mob_kind=args["mob_kind"],
            amount=int(args.get("amount") or 1),
            **scope(ctx, args),
        )

    register(
        "quests.record_kill",
        CAP_QUESTS,
        "Count kills of a kind of creature against the active quest.",
        (
            Param("mob_kind", "str", max_length=80),
            Param("amount", "int", required=False, minimum=1, maximum=1000),
        ),
        quests_record_kill,
    )

    async def quests_evaluate(ctx: CallContext, args: dict[str, Any]) -> Any:
        where = scope(ctx, args)
        quest = await port.call("quests", "get_active_quest", **where)
        return await port.call(
            "quests",
            "evaluate_quest_objectives",
            quest=quest,
            **_given(args, "inventory_counts", "dimension", "has_base", "has_bed"),
        )

    register(
        "quests.evaluate",
        CAP_QUESTS,
        "Which objectives of the active quest these facts satisfy: {complete, satisfied, pending}.",
        (
            Param("inventory_counts", "object", required=False),
            Param("dimension", "str", required=False, max_length=64),
            Param("has_base", "bool", required=False),
            Param("has_bed", "bool", required=False),
        ),
        quests_evaluate,
    )
