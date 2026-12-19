"""Slash commands an extension adds (capability ``commands.register``).

An extension that owns a feature owns its commands too, so the Core does not need to know
their names. ``commands.register`` announces one command: the Core puts it in the command
registry (so every interface answers it and ``/help`` lists it) and, when somebody runs it,
calls ``command.run`` on the extension with the words after the command name and the Interface
Path of the chat it was typed in. The extension answers with the text to send back.

What the Core keeps in its own hands:

* the trainer check: a command registered here is run only for the operator, like every
  other command (the registry decides, the extension never sees anybody else);
* the names: an extension cannot take a command the Core or a component already has, nor
  one another extension registered, so it cannot replace ``/help`` or ``/cortex``;
* the clean-up: when the extension stops, its commands go away with it.
"""

from __future__ import annotations

import re
from typing import Any, Awaitable, Callable, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param, Session

CAP_COMMANDS = "commands.register"

MAX_COMMANDS = 24
MAX_ARGS = 32
MAX_ARG = 400
MAX_REPLY = 4000
RUN_TIMEOUT = 60.0

_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_LINE = re.compile(r"[^\x00-\x1f]*")


class CommandPort(Protocol):
    """The command registry, as far as the gateway needs it."""

    def has(self, name: str) -> bool: ...

    def register(
        self,
        name: str,
        handler: Callable[..., Awaitable[str]],
        usage: str,
        description: str,
    ) -> None: ...

    def unregister(self, name: str) -> None: ...


class CoreCommandPort:
    """The Core's own registry (``core.command_registry``)."""

    def has(self, name: str) -> bool:
        from core import command_registry

        return command_registry.get_handler(name) is not None

    def register(
        self,
        name: str,
        handler: Callable[..., Awaitable[str]],
        usage: str,
        description: str,
    ) -> None:
        from core import command_registry

        command_registry.register_command(
            name, handler, usage=usage, description=description
        )

    def unregister(self, name: str) -> None:
        from core import command_registry

        command_registry.unregister_command(name)


def _path_of(context: Any) -> str:
    """The Interface Path of the chat the command was typed in (``""`` when unknown)."""
    if not isinstance(context, dict):
        return ""
    path = context.get("interface_path")
    if not path:
        path = getattr(context.get("wrapped"), "interface_path", "")
    return path[:200] if isinstance(path, str) else ""


def _reply(result: Any) -> str:
    """The text to send back: the extension's ``{"text": ...}`` or a plain string."""
    if isinstance(result, dict):
        result = result.get("text", "")
    return result[:MAX_REPLY] if isinstance(result, str) else ""


def register_command_api(gateway: Gateway, port: CommandPort | None = None) -> None:
    """Register ``commands.register`` and ``commands.unregister`` on the gateway."""
    registry = port or CoreCommandPort()
    owners: dict[str, str] = {}  # command name -> extension id

    def runner(extension_id: str, name: str) -> Callable[..., Awaitable[str]]:
        async def run(*words: str, interface_context: Any = None) -> str:
            session = gateway.sessions.get(extension_id)
            if session is None:
                return f"❌ /{name}: the extension that provides it is not running."
            args = [str(w)[:MAX_ARG] for w in words[:MAX_ARGS]]
            try:
                result = await session.call(
                    "command.run",
                    {
                        "name": name,
                        "args": args,
                        "interface_path": _path_of(interface_context),
                    },
                    timeout=RUN_TIMEOUT,
                )
            except RpcError as exc:
                return f"❌ /{name}: {exc.message[:200]}"
            return _reply(result)

        return run

    def drop(extension_id: str, name: str) -> None:
        if owners.get(name) == extension_id:
            del owners[name]
            registry.unregister(name)

    async def forget(extension_id: str) -> None:
        for name in [n for n, owner in owners.items() if owner == extension_id]:
            drop(extension_id, name)

    async def register(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        name = args["name"]
        owner = owners.get(name)
        if owner not in (None, ctx.extension_id) or (
            owner is None and registry.has(name)
        ):
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"the command /{name} already exists"
            )
        if owner is None:
            mine = sum(1 for o in owners.values() if o == ctx.extension_id)
            if mine >= MAX_COMMANDS:
                raise RpcError(
                    ErrorCode.INVALID_PARAMS,
                    f"an extension has at most {MAX_COMMANDS} commands",
                )
        owners[name] = ctx.extension_id
        registry.register(
            name,
            runner(ctx.extension_id, name),
            args["usage"],
            args["description"],
        )
        return {"ok": True}

    async def unregister(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        drop(ctx.extension_id, args["name"])
        return {"ok": True}

    gateway.register(
        ApiMethod(
            "commands.register",
            CAP_COMMANDS,
            (
                Param("name", max_length=32, pattern=_NAME),
                Param(
                    "usage", required=False, default="", max_length=100, pattern=_LINE
                ),
                Param(
                    "description",
                    required=False,
                    default="",
                    max_length=200,
                    pattern=_LINE,
                ),
            ),
            register,
            "Add a slash command; running it calls command.run on the extension.",
        )
    )
    gateway.register(
        ApiMethod(
            "commands.unregister",
            CAP_COMMANDS,
            (Param("name", max_length=32, pattern=_NAME),),
            unregister,
            "Remove one of the extension's own commands.",
        )
    )

    def on_attach(session: Session) -> None:
        session.on_close(lambda: forget(session.extension_id))

    gateway.on_attach.append(on_attach)
