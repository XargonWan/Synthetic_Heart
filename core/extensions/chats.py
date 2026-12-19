"""Delivering to a chat that is not the extension's own (capability ``chats.deliver``).

An extension that is not an interface (a weather report, a web search, a document reader) still
has things to say to a person: *send them this*, or *ask the model to tell them*. It may not pick
a chat: the **operator** does, in a setting of the extension marked ``chat = true`` in its
manifest (a full path such as ``telegram_bot/12345``, or a bare interface id, which means the
trainer on it). The extension names the **setting** (``target``); the Core reads what the
operator typed there, resolves it and delivers it through the same path the model's own
``send_message`` takes (sandbox for files, history, aliases, capability drops). So an extension
can reach exactly the chats its operator wrote down, and none other.

* ``chats.send``: a message, with optional files the extension made in its data directory.
* ``chats.turn``: one background turn of the model, whose answer goes to that chat.

Both are rate-limited here, because a message reaches a person and a turn costs a model call.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param
from core.extensions.manifest import ConfigField

CAP_CHATS = "chats.deliver"
MAX_TEXT = 8000
MAX_FILES = 4
MAX_CONTEXT_BYTES = 4096
#: Deliveries one extension may make per window, and the window (seconds).
RATE_LIMIT = 20
RATE_WINDOW = 60.0


class ChatsPort(Protocol):
    def destination(self, value: str) -> str | None:
        """The interface path ``value`` stands for, or ``None``: a full path as it is, a bare
        interface id as that interface's trainer, only when the interface is running."""

    async def send(
        self, path: str, text: str, media: list[str], voice: bool
    ) -> dict[str, Any]:
        """Deliver ``text`` and the Core's own ``media`` copies to ``path``."""

    async def turn(
        self, path: str, text: str, context: dict[str, Any], reason: str
    ) -> bool:
        """Queue one background turn whose answer goes to ``path``."""


def register_chats_api(
    gateway: Gateway,
    port: ChatsPort,
    read_config: Callable[[str, ConfigField], Any],
    media: Callable[[], Any],
    *,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Register ``chats.send`` and ``chats.turn`` on the gateway."""
    recent: dict[str, deque[float]] = {}

    def where(ctx: CallContext, target: str) -> str | None:
        field = next((f for f in ctx.manifest.config if f.key == target), None)
        if field is None or not field.chat:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"{target!r} is not one of your settings marked chat = true",
            )
        value = str(read_config(ctx.extension_id, field) or "").strip()
        return port.destination(value) if value else None

    def limit(ctx: CallContext, method: str) -> None:
        now = clock()
        window = recent.setdefault(ctx.extension_id, deque())
        while window and now - window[0] > RATE_WINDOW:
            window.popleft()
        if len(window) >= RATE_LIMIT:
            gateway.record(ctx.extension_id, method, "rate_limited", "")
            raise RpcError(
                ErrorCode.QUOTA_EXCEEDED,
                f"at most {RATE_LIMIT} deliveries every {int(RATE_WINDOW)} seconds",
            )
        window.append(now)

    async def send(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        path = where(ctx, args["target"])
        text = args["text"]
        raw_files = args["files"]
        if not text.strip() and not raw_files:
            raise RpcError(ErrorCode.INVALID_PARAMS, "nothing to send")
        if not isinstance(raw_files, list) or len(raw_files) > MAX_FILES:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"files is a list of at most {MAX_FILES} paths",
            )
        if path is None:
            return {"delivered": False, "reason": "no destination is set"}
        limit(ctx, "chats.send")
        paths: list[str] = []
        if raw_files:
            bridge = media()
            if bridge is None:
                return {"delivered": False, "reason": "files cannot be sent now"}
            try:
                copies = await bridge.import_inbound(
                    ctx.extension_id,
                    [{"path": str(p), "filename": ""} for p in raw_files],
                )
            except Exception as exc:  # noqa: BLE001 - a path outside the data directory
                raise RpcError(ErrorCode.INVALID_PARAMS, f"files: {exc}") from None
            paths = [str(c["path"]) for c in copies]
        answer = await port.send(path, text, paths, bool(args["voice"]))
        gateway.record(
            ctx.extension_id,
            "chats.send",
            "ok" if answer.get("delivered") else "failed",
            "",
        )
        return {"delivered": bool(answer.get("delivered"))}

    async def turn(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        path = where(ctx, args["target"])
        context = args["context"]
        try:
            size = len(json.dumps(context, separators=(",", ":"), allow_nan=False))
        except (TypeError, ValueError):
            raise RpcError(ErrorCode.INVALID_PARAMS, "context is not valid JSON")
        if size > MAX_CONTEXT_BYTES:
            raise RpcError(
                ErrorCode.QUOTA_EXCEEDED,
                f"context is larger than {MAX_CONTEXT_BYTES} bytes",
            )
        if not args["text"].strip():
            raise RpcError(ErrorCode.INVALID_PARAMS, "text must not be empty")
        if path is None:
            return {"queued": False, "reason": "no destination is set"}
        limit(ctx, "chats.turn")
        queued = await port.turn(path, args["text"], context, ctx.extension_id)
        return {"queued": bool(queued)}

    gateway.register(
        ApiMethod(
            "chats.send",
            CAP_CHATS,
            (
                Param("target", max_length=64),
                Param("text", required=False, default="", max_length=MAX_TEXT),
                Param("files", "json", required=False, default=[]),
                Param("voice", "bool", required=False, default=False),
            ),
            send,
            "Send a message (and files you made) to the chat the operator set in one of "
            "your chat settings.",
            timeout=60.0,
        )
    )
    gateway.register(
        ApiMethod(
            "chats.turn",
            CAP_CHATS,
            (
                Param("target", max_length=64),
                Param("text", max_length=MAX_TEXT),
                Param("context", "object", required=False, default={}),
            ),
            turn,
            "Ask the model, in the background, to tell the chat the operator set in one of "
            "your chat settings.",
            timeout=15.0,
        )
    )


class CoreChats:
    """``ChatsPort`` backed by the Core's interface registry and message path."""

    def destination(self, value: str) -> str | None:
        from core.core_initializer import INTERFACE_REGISTRY

        name = value.split("/", 1)[0]
        if name not in INTERFACE_REGISTRY:
            return None
        if "/" in value:
            return value
        from core.config import get_trainer_id

        trainer = get_trainer_id(name)
        return None if trainer is None else f"{name}/{trainer}"

    async def send(
        self, path: str, text: str, media: list[str], voice: bool
    ) -> dict[str, Any]:
        from core.action_parser import _dispatch_send_message

        payload: dict[str, Any] = {"interface_path": path, "text": text}
        if media:
            payload["media"] = media
        if voice:
            payload["send_as_voice"] = True
        result = await _dispatch_send_message(
            {"type": "send_message", "payload": payload}, {}, None, None
        )
        failed = isinstance(result, dict) and (
            result.get("ok") is False or result.get("status") == "error"
        )
        return {"delivered": not failed}

    async def turn(
        self, path: str, text: str, context: dict[str, Any], reason: str
    ) -> bool:
        from datetime import datetime, timezone
        from types import SimpleNamespace

        from core.core_initializer import INTERFACE_REGISTRY

        name = path.split("/", 1)[0]
        interface = INTERFACE_REGISTRY.get(name)
        if interface is None:
            return False
        chat_part = path.rsplit("/", 1)[-1]
        try:
            chat_id: Any = int(chat_part)
        except ValueError:
            chat_id = chat_part
        hint = (
            f"Send it as a message on interface_path '{path}': emit a send_message action "
            "addressed to that interface_path. "
        )
        # The turn is anchored to the real recipient: without it the delivery would go to
        # ``<interface>/-1``.
        message = SimpleNamespace(
            chat_id=chat_id,
            message_id=f"ext_chat_turn_{reason}_{time.monotonic_ns()}",
            text=hint + text,
            interface_path=path,
            date=datetime.now(timezone.utc),
            from_user=SimpleNamespace(
                id=0, username="extension", full_name="Extension"
            ),
            chat=SimpleNamespace(id=chat_id, type="private"),
        )
        # Queue it like any other background turn (a web-search second pass, a reminder):
        # the Core's consumer runs it when it is its turn and yields to people. Running
        # the model here would hold the gateway call for the whole turn (minutes), and it
        # is cancelled at the call's timeout, so nothing was ever delivered.
        from core import message_queue

        await message_queue.enqueue_low_priority(
            interface,
            message,
            context_memory={
                "skip_history": True,
                "beat_type": "extension_delivery",
                "allowed_action_types": ["send_message"],
                "extension": {"id": reason, "context": context},
            },
            interface_id=name,
            original_message=None,
            priority=message_queue.PRIORITY_LOW,
        )
        return True
