"""The extension side of the connection: :class:`Context` and the run loop.

An extension's entry point is ``async def main(ctx: Context)``. It runs until it
returns or until the Core asks it to stop (``ctx.stopping`` is set; the task is
cancelled after the grace period).

Everything an extension can do goes through ``ctx``: each call is an RPC request
that the Core checks against the permissions the extension declared and the user
granted. Nothing here imports ``core``. Standard library only.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import inspect
import json
import os
import secrets
import sys
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path
from typing import Any, cast

from synth_sdk import __version__
from synth_sdk.live import LiveEngine, LiveSession
from synth_sdk.rpc import (
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ErrorCode,
    RpcError,
    RpcPeer,
)

EventCallback = Callable[[str, Any], Awaitable[None] | None]
DEFAULT_STOP_GRACE = 5.0


class PermissionDenied(RpcError):
    """The Core refused the call: the capability is not declared or not granted."""


def _raise_typed(error: RpcError) -> RpcError:
    if error.code == ErrorCode.PERMISSION_DENIED:
        return PermissionDenied(error.code, error.message, error.data)
    return error


class _Namespace:
    def __init__(self, ctx: Context) -> None:
        self._ctx = ctx


class Log(_Namespace):
    """Log lines go to the Core log, tagged with this extension's id."""

    def _write(self, level: str, message: str) -> None:
        self._ctx.fire("log.write", {"level": level, "message": str(message)[:4000]})

    def debug(self, message: str) -> None:
        self._write("debug", message)

    def info(self, message: str) -> None:
        self._write("info", message)

    def warning(self, message: str) -> None:
        self._write("warning", message)

    def error(self, message: str) -> None:
        self._write("error", message)


class Config(_Namespace):
    """The extension's own declared configuration keys."""

    async def get(self, key: str) -> Any:
        return (await self._ctx.call("config.get", key=key))["value"]

    async def all(self) -> dict[str, Any]:
        return (await self._ctx.call("config.all"))["values"]


class Storage(_Namespace):
    """Key/value storage private to this extension (JSON values)."""

    async def get(self, key: str, default: Any = None) -> Any:
        result = await self._ctx.call("storage.get", key=key)
        return result["value"] if result["found"] else default

    async def set(self, key: str, value: Any) -> None:
        await self._ctx.call("storage.set", key=key, value=value)

    async def delete(self, key: str) -> bool:
        return bool((await self._ctx.call("storage.delete", key=key))["deleted"])

    async def keys(self, prefix: str = "", limit: int = 1000) -> list[str]:
        return list(
            (await self._ctx.call("storage.keys", prefix=prefix, limit=limit))["keys"]
        )


class Stats(_Namespace):
    """Statistics. Series names are prefixed with the extension id by the Core."""

    def incr(self, name: str, n: int = 1, **labels: str) -> None:
        self._ctx.fire("stats.incr", {"name": name, "n": n, "labels": labels})

    def observe(self, name: str, seconds: float, **labels: str) -> None:
        self._ctx.fire(
            "stats.observe", {"name": name, "seconds": seconds, "labels": labels}
        )

    def gauge(self, name: str, value: float) -> None:
        self._ctx.fire("stats.gauge", {"name": name, "value": value})

    async def snapshot(self, prefix: str = "", days: int = 1) -> dict[str, Any]:
        """Read statistics (capability ``stats.read``): ``{"today", "days", "counters",
        "timings", "gauges"}``, only the series that start with ``prefix``, counters
        summed over ``days`` days. Your own series are ``ext.<your id with "." for "/">.``
        followed by the name you recorded."""
        return dict(await self._ctx.call("stats.snapshot", prefix=prefix, days=days))


class Extensions(_Namespace):
    """The other extensions, as facts (capability ``extensions.list``). Read-only."""

    async def all(self) -> list[dict[str, Any]]:
        """Every extension: ``{id, name, version, description, kind, enabled, running,
        provides, stats_prefix}``. ``stats_prefix`` is where its statistics are, for
        :meth:`Stats.snapshot`."""
        return list((await self._ctx.call("extensions.list"))["extensions"])


class Events(_Namespace):
    """Publish and subscribe to topics."""

    async def publish(self, topic: str, payload: Any = None) -> int:
        params: dict[str, Any] = {"topic": topic}
        if payload is not None:
            params["payload"] = payload
        return int((await self._ctx.call("events.publish", **params))["delivered"])

    async def subscribe(self, topic: str, callback: EventCallback) -> None:
        await self._ctx.call("events.subscribe", topic=topic)
        self._ctx._subscriptions.setdefault(topic, []).append(callback)  # noqa: SLF001

    async def unsubscribe(self, topic: str) -> None:
        await self._ctx.call("events.unsubscribe", topic=topic)
        self._ctx._subscriptions.pop(topic, None)  # noqa: SLF001


class Interfaces(_Namespace):
    """Chat interfaces: announce one, deliver incoming messages, send replies.

    An interface is a connection to a chat platform. Declare it in the manifest
    (``[[provides.interfaces]]`` with its ``paths``), call :meth:`register`, feed
    messages in with :meth:`inbound` and implement :meth:`on_send_message` to
    deliver the Core's replies. The Core owns the chat history, the command
    handling and the message queue: you only report what happened on the platform.
    """

    async def register(
        self,
        interface_id: str,
        *,
        display_name: str,
        bot_id: str | None = None,
        bot_username: str | None = None,
        path_hint: str = "",
        description: str = "",
        resolve_names: bool = False,
        capabilities: list[str] | None = None,
        actions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "interface_id": interface_id,
            "display_name": display_name,
            "path_hint": path_hint,
            "description": description,
            "resolve_names": resolve_names,
        }
        if capabilities is not None:
            # "send_message" is implied. "send_file", "send_audio" and "send_voice"
            # ask the Core to hand you attachments in replies (see on_send_message);
            # "activity" asks for "typing..." signals (see on_activity).
            params["capabilities"] = capabilities
        if actions:
            # Extra actions the model may use on this interface. Each name must be
            # declared in the manifest (``actions = [...]``); the definition is
            # ``{"description", "fields": {name: {"type": "string|integer|boolean",
            # "description", "example", "optional"}}, "notes": [...]}``. Handle them
            # with :meth:`on_action`.
            params["actions"] = actions
        if bot_id is not None:
            params["bot_id"] = str(bot_id)
        if bot_username is not None:
            params["bot_username"] = bot_username
        return dict(await self._ctx.call("interfaces.register", **params))

    async def set_state(
        self, interface_id: str, enabled: bool, reason: str | None = None
    ) -> None:
        """Say whether the interface can deliver right now (for example, a user
        account that is not logged in is registered but disabled, so its setup panel
        can be shown). A disabled interface fails sends; ``reason`` is shown."""
        params: dict[str, Any] = {"interface_id": interface_id, "enabled": enabled}
        if reason:
            params["reason"] = reason
        await self._ctx.call("interfaces.set_state", **params)

    async def unregister(self, interface_id: str) -> bool:
        result = await self._ctx.call(
            "interfaces.unregister", interface_id=interface_id
        )
        return bool(result["unregistered"])

    @staticmethod
    def _message_params(
        interface_id: str,
        path: str,
        *,
        text: str,
        sender_id: str,
        sender_name: str,
        sender_full_name: str | None,
        message_id: str | None,
        chat_id: str | None,
        thread_id: str | None,
        chat_type: str,
        chat_title: str | None,
        sender_username: str | None,
        chat_username: str | None,
        reply_to: dict[str, Any] | None,
        forwarded_from: dict[str, Any] | None,
        timestamp: str | None,
        human_count: int | None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "interface_id": interface_id,
            "path": path,
            "text": text,
            "sender_id": str(sender_id),
            "sender_name": sender_name,
            "chat_type": chat_type,
        }
        for key, value in (
            ("sender_full_name", sender_full_name),
            ("message_id", None if message_id is None else str(message_id)),
            ("chat_id", None if chat_id is None else str(chat_id)),
            ("thread_id", None if thread_id is None else str(thread_id)),
            ("timestamp", timestamp),
            ("chat_title", chat_title),
            ("sender_username", sender_username),
            ("chat_username", chat_username),
            ("reply_to", reply_to),
            ("forwarded_from", forwarded_from),
            ("human_count", human_count),
        ):
            if value is not None:
                params[key] = value
        return params

    async def inbound(
        self,
        interface_id: str,
        path: str,
        *,
        text: str,
        sender_id: str,
        sender_name: str,
        sender_full_name: str | None = None,
        message_id: str | None = None,
        chat_id: str | None = None,
        thread_id: str | None = None,
        chat_type: str = "private",
        chat_title: str | None = None,
        sender_username: str | None = None,
        chat_username: str | None = None,
        reply_to: dict[str, Any] | None = None,
        forwarded_from: dict[str, Any] | None = None,
        skip_mention_check: bool = False,
        is_explicit_trigger: bool = False,
        is_voice_input: bool = False,
        timestamp: str | None = None,
        human_count: int | None = None,
        attachments: list[dict[str, Any]] | None = None,
        unreceived: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Deliver a message received on the platform. Returns ``{"queued": True}``
        or ``{"handled": "command"}``.

        ``attachments`` are files you saved under your own data directory (use
        :meth:`Context.inbox_path`), each ``{"path", "filename", "mime_type"}``. The
        Core checks that every path is really inside your data directory, copies the
        file, and refuses the whole message otherwise. The files are yours to delete
        as soon as this call returns. The media of the message ``reply_to`` points at go in
        ``reply_to["attachments"]`` (same shape; a reply to a photo hands over the photo, so
        the model sees what the reply is about): a message carries its own attachments or
        the quoted ones, not both.

        ``forwarded_from`` says who first said a forwarded message, for any kind of
        message: ``{"sender_id", "sender_name", "date"}`` (all optional). The Core
        tells the model it is not the user's own words, and a forwarded voice note is
        never taken as the user speaking.

        ``unreceived`` lists the files that came with the message but that you could not
        hand over, each ``{"filename", "reason", "size"?}`` with ``reason`` one of
        ``too_large``, ``platform_limit``, ``download_failed``, ``unsupported``, ``not_handled``.
        The Core tells the model the file is missing, so it never answers as if it had read it."""
        params = self._message_params(
            interface_id,
            path,
            text=text,
            sender_id=sender_id,
            sender_name=sender_name,
            sender_full_name=sender_full_name,
            message_id=message_id,
            chat_id=chat_id,
            thread_id=thread_id,
            chat_type=chat_type,
            chat_title=chat_title,
            sender_username=sender_username,
            chat_username=chat_username,
            reply_to=reply_to,
            forwarded_from=forwarded_from,
            timestamp=timestamp,
            human_count=human_count,
        )
        params.update(
            skip_mention_check=skip_mention_check,
            is_explicit_trigger=is_explicit_trigger,
            is_voice_input=is_voice_input,
        )
        if attachments is not None:
            params["attachments"] = attachments
        if unreceived:
            params["unreceived"] = unreceived
        return dict(await self._ctx.call("interfaces.inbound", **params))

    async def backlog(
        self,
        interface_id: str,
        path: str,
        *,
        text: str,
        sender_id: str,
        sender_name: str,
        sender_full_name: str | None = None,
        message_id: str | None = None,
        chat_id: str | None = None,
        thread_id: str | None = None,
        chat_type: str = "private",
        chat_title: str | None = None,
        sender_username: str | None = None,
        chat_username: str | None = None,
        reply_to: dict[str, Any] | None = None,
        forwarded_from: dict[str, Any] | None = None,
        timestamp: str | None = None,
        human_count: int | None = None,
    ) -> dict[str, Any]:
        """File a message that arrived while you were away (history delivered late): it
        goes in the chat history under its own ``timestamp`` and nothing else happens, so
        no command runs, no turn starts and no media is taken. Returns ``{"stored": True}``."""
        params = self._message_params(
            interface_id,
            path,
            text=text,
            sender_id=sender_id,
            sender_name=sender_name,
            sender_full_name=sender_full_name,
            message_id=message_id,
            chat_id=chat_id,
            thread_id=thread_id,
            chat_type=chat_type,
            chat_title=chat_title,
            sender_username=sender_username,
            chat_username=chat_username,
            reply_to=reply_to,
            forwarded_from=forwarded_from,
            timestamp=timestamp,
            human_count=human_count,
        )
        return dict(await self._ctx.call("interfaces.backlog", **params))

    async def request(
        self,
        interface_id: str,
        path: str,
        *,
        text: str,
        sender_id: str,
        sender_name: str,
        sender_full_name: str | None = None,
        message_id: str | None = None,
        chat_id: str | None = None,
        thread_id: str | None = None,
        chat_type: str = "private",
        chat_title: str | None = None,
        sender_username: str | None = None,
        chat_username: str | None = None,
        reply_to: dict[str, Any] | None = None,
        forwarded_from: dict[str, Any] | None = None,
        is_explicit_trigger: bool = False,
        is_voice_input: bool = False,
        timestamp: str | None = None,
        human_count: int | None = None,
        attachments: list[dict[str, Any]] | None = None,
        unreceived: list[dict[str, Any]] | None = None,
        history: list[dict[str, str]] | None = None,
        reply_timeout: float = 0.0,
    ) -> dict[str, Any]:
        """Deliver the message of a request/response interface (an HTTP API) and wait for
        the turn: ``{"queued", "reply", "pending", "timed_out"}``, or
        ``{"handled": "command", "reply", "pending"}`` for a ``/command``. ``history`` is
        the conversation the caller sent along; ``reply_timeout`` bounds the wait (0 = the
        Core's default). ``pending`` is true when the answer will arrive later, as a normal
        delivery (an agent turn runs detached)."""
        params = self._message_params(
            interface_id,
            path,
            text=text,
            sender_id=sender_id,
            sender_name=sender_name,
            sender_full_name=sender_full_name,
            message_id=message_id,
            chat_id=chat_id,
            thread_id=thread_id,
            chat_type=chat_type,
            chat_title=chat_title,
            sender_username=sender_username,
            chat_username=chat_username,
            reply_to=reply_to,
            forwarded_from=forwarded_from,
            timestamp=timestamp,
            human_count=human_count,
        )
        params.update(
            is_explicit_trigger=is_explicit_trigger,
            is_voice_input=is_voice_input,
            reply_timeout=reply_timeout,
        )
        if attachments is not None:
            params["attachments"] = attachments
        if unreceived:
            params["unreceived"] = unreceived
        if history is not None:
            params["history"] = history
        # A turn can take minutes: wait as long as the Core is allowed to hold the call.
        patient = (reply_timeout or 900.0) + 60.0
        return dict(await self._ctx.call("interfaces.request", patient, **params))

    def on_send_message(
        self,
        handler: Callable[[str, dict[str, Any], dict[str, Any]], Awaitable[Any] | Any],
    ) -> None:
        """Deliver a reply. ``handler(interface_id, payload, origin)`` returns
        ``True``/``False`` or ``{"ok": bool}``. ``payload`` has ``text``,
        ``interface_path`` and optionally ``reply_to``; ``origin`` describes the
        message being answered (``message_id``, ``interface_path``).

        When you registered with ``send_file``/``send_audio``/``send_voice``,
        ``payload["attachments"]`` may hold files to send, each
        ``{"path", "name", "mime_type", "kind", "size"}`` (``kind`` is ``image``,
        ``video``, ``audio`` or ``document``), and ``payload["send_as_voice"]`` asks
        for audio to go as a voice note. The files are copies **readable by you
        only and deleted when this handler returns**: send them before returning."""

        async def adapter(params: dict[str, Any]) -> Any:
            result: Any = handler(
                str(params.get("interface_id", "")),
                dict(params.get("payload") or {}),
                dict(params.get("origin") or {}),
            )
            if asyncio.iscoroutine(result):
                result = await result
            ok = (
                cast(dict[str, Any], result).get("ok")
                if isinstance(result, dict)
                else result
            )
            return {"ok": bool(ok)}

        self._ctx.handle("interface.send_message", adapter)

    async def seen(
        self, interface_id: str, path: str, sender_id: str, timestamp: str
    ) -> bool:
        """Whether the Core already has the message from ``sender_id`` sent at
        ``timestamp`` (ISO-8601) under ``path``. For catching up after downtime."""
        result = await self._ctx.call(
            "interfaces.seen",
            interface_id=interface_id,
            path=path,
            sender_id=str(sender_id),
            timestamp=timestamp,
        )
        return bool(result["seen"])

    async def trainer(self, interface_id: str) -> str | None:
        """The trainer id the operator configured for this interface, if any."""
        result = await self._ctx.call("interfaces.trainer", interface_id=interface_id)
        value = result["trainer_id"]
        return None if value is None else str(value)

    def on_action(
        self,
        handler: Callable[
            [str, str, dict[str, Any], dict[str, Any]], Awaitable[Any] | Any
        ],
    ) -> None:
        """Run one of the interface's own actions. ``handler(interface_id, name,
        payload, context)`` returns ``{"status": "success"|"failed", "message": str}``.

        ``context`` is what you passed to :meth:`Turns.request` when this action
        answers one of the turns you started, and ``{}`` otherwise."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")),
                str(params.get("name", "")),
                dict(params.get("payload") or {}),
                dict(params.get("context") or {}),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return result if isinstance(result, dict) else {"status": "failed"}

        self._ctx.handle("interface.action", adapter)

    def on_reaction(
        self, handler: Callable[[str, str, str, str], Awaitable[Any] | Any]
    ) -> None:
        """React to a message. ``handler(interface_id, chat_id, message_id, emoji)``
        returns ``True``/``False``. Register with the ``reaction`` capability."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")),
                str(params.get("chat_id") or ""),
                str(params.get("message_id") or ""),
                str(params.get("emoji", "")),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return {"ok": bool(result)}

        self._ctx.handle("interface.reaction", adapter)

    def on_set_avatar(
        self,
        handler: Callable[[str, bytes | None, str | None, bool], Awaitable[Any] | Any],
    ) -> None:
        """Apply the synth avatar. ``handler(interface_id, png_or_None, version,
        force)`` returns ``True`` when something was applied; ``None`` bytes mean the
        avatar was removed. Register with the ``avatar`` capability."""

        async def adapter(params: dict[str, Any]) -> Any:
            raw = params.get("image")
            image = base64.b64decode(raw) if isinstance(raw, str) else None
            result = handler(
                str(params.get("interface_id", "")),
                image,
                params.get("version"),
                bool(params.get("force")),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return {"ok": bool(result)}

        self._ctx.handle("interface.set_avatar", adapter)

    def on_call_control(
        self,
        start: Callable[[str, str], Awaitable[Any] | Any],
        end: Callable[[str, str], Awaitable[Any] | Any],
    ) -> None:
        """Dial out and hang up. ``start(interface_id, user_id)`` and ``end(...)``
        return ``{"status": "success"|"failed", "message": str}``. Register with the
        ``call`` capability."""

        def wrap(
            handler: Callable[[str, str], Awaitable[Any] | Any],
        ) -> Callable[[dict[str, Any]], Awaitable[Any]]:
            async def adapter(params: dict[str, Any]) -> Any:
                result = handler(
                    str(params.get("interface_id", "")),
                    str(params.get("user_id") or ""),
                )
                if asyncio.iscoroutine(result):
                    result = await result
                return result if isinstance(result, dict) else {"status": "failed"}

            return adapter

        self._ctx.handle("interface.start_call", wrap(start))
        self._ctx.handle("interface.end_call", wrap(end))

    def on_activity(
        self,
        handler: Callable[[str, str, str], Awaitable[Any] | Any],
    ) -> None:
        """Show that SyntH is busy. ``handler(interface_id, path, kind)`` is called
        with ``kind`` one of ``typing``, ``record_audio``, ``upload_audio`` or
        ``upload_file``. Register the interface with the ``activity`` capability
        to receive these. Failures are ignored by the Core."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")),
                str(params.get("interface_path", "")),
                str(params.get("kind", "")),
            )
            if asyncio.iscoroutine(result):
                await result
            return {"ok": True}

        self._ctx.handle("interface.activity", adapter)

    def on_resolve_names(
        self,
        handler: Callable[[str, str | None, str | None], Awaitable[Any] | Any],
    ) -> None:
        """Provide live names. ``handler(interface_id, chat_id, thread_id)`` returns
        ``{"chat_name": ..., "message_thread_name": ...}``. Register the interface with
        ``resolve_names=True`` to have it called."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")),
                params.get("chat_id"),
                params.get("thread_id"),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return result if isinstance(result, dict) else {}

        self._ctx.handle("interface.resolve_names", adapter)


class Actions(_Namespace):
    """Things the model may do through you (capability ``actions.provide``).

    List the action names in the manifest (``[provides] actions = [...]``), describe them with
    :meth:`provide` once you are ready, and answer each use in a handler given to
    :meth:`on_execute`. The Core validates the payload against the fields you declare and its
    safety policy applies to every call."""

    async def provide(
        self, actions: dict[str, dict[str, Any]], *, display_name: str = ""
    ) -> list[str]:
        """Register (or replace) your actions. Each spec: ``{"description", "fields":
        {name: {"type": "string"|"integer"|"number"|"boolean", "optional", "description",
        "example"}}, "notes": [...], "security_level": "low"|"medium"|"high",
        "external_effects": [...]}``. Returns the names registered."""
        reply = await self._ctx.call(
            "actions.provide", actions=actions, display_name=display_name
        )
        return list(reply["registered"])

    async def inject(self, blocks: dict[str, dict[str, str]]) -> list[str]:
        """Put blocks of text in **every** prompt: ``{name: {"heading": "Weather", "text":
        "..."}}`` (at most 8, 4,000 characters each). The list replaces the last one you sent,
        and ``{}`` removes them. Push when your data changes: a prompt never waits for you."""
        reply = await self._ctx.call("actions.inject", blocks=blocks)
        return list(reply["blocks"])

    def on_execute(
        self,
        handler: Callable[
            [str, dict[str, Any], dict[str, Any]],
            Awaitable[dict[str, Any]] | dict[str, Any],
        ],
    ) -> None:
        """``handler(name, payload, turn)`` answers a use of one of your actions with
        ``{"status": "success" | "failed" | ..., "message": text}`` (text the model reads). Add
        ``"files": [{"path", "filename", "mime_type"}]`` (at most 4, inside your own data directory,
        such as a picture you made) and the Core copies them into its media tree and gives the model
        its own paths to attach to a message; your copies are removed. ``turn`` is ``{"beat":
        bool, "beat_type": str}``: whether the synth is on one of its own beats (an action that
        changes the world may refuse then)."""

        async def adapter(params: dict[str, Any]) -> dict[str, Any]:
            result: Any = handler(
                str(params.get("name", "")),
                dict(params.get("payload") or {}),
                dict(params.get("turn") or {}),
            )
            if asyncio.iscoroutine(result):
                result = await result
            if not isinstance(result, dict):
                return {}
            return {str(k): v for k, v in result.items()}

        self._ctx.handle("action.execute", adapter)


class Timezone(_Namespace):
    """The house's time zone (capability ``time.house_zone``)."""

    async def set(self, zone: str) -> str:
        """Tell the Core the zone the household lives in (an IANA name, ``Europe/Rome``): its
        clock follows it, with the ``TZ`` setting as the fallback. ``""`` gives the clock back.
        Returns the zone in force. An unknown name is refused."""
        return str((await self._ctx.call("timezone.set", zone=zone))["zone"])


class Legacy(_Namespace):
    """The old settings of the plugin this extension replaces (capability ``legacy.read``).

    Declare the key prefixes in the manifest (``[permissions] legacy = ["HASS_"]``). The Core
    answers only with keys that start with one of them, from a read-only snapshot taken before
    the old plugin went away. Carry the values over once, then record that you did in your own
    storage: the snapshot never changes and the Core does not remember who read it."""

    async def read(self) -> dict[str, Any]:
        """``{"available": bool, "config": {key: value}, "env": {key: value}}``. ``config`` is
        the old settings table, ``env`` the old ``.env`` file; the old plugins let ``env`` win."""
        result = await self._ctx.call("legacy.read")
        return dict(result) if isinstance(result, dict) else {"available": False}


class Chats(_Namespace):
    """Delivering to a chat the operator named (capability ``chats.deliver``).

    ``target`` is the key of one of your settings marked ``chat = true`` in the manifest: the
    operator types the destination there (a path such as ``telegram_bot/12345``, or an
    interface id for its trainer), so you can reach those chats and no other."""

    async def send(
        self,
        target: str,
        text: str = "",
        *,
        files: list[str] | None = None,
        voice: bool = False,
    ) -> bool:
        """Send a message to that chat. ``files`` are paths inside your own data directory
        (the Core copies them). ``voice`` sends the audio as a voice message. Returns
        whether it was delivered: ``False`` when the operator left the setting empty."""
        result = await self._ctx.call(
            "chats.send", target=target, text=text, files=files or [], voice=voice
        )
        return bool(result["delivered"])

    async def turn(
        self, target: str, text: str, *, context: dict[str, Any] | None = None
    ) -> bool:
        """Ask the model, in the background, to tell that chat what ``text`` asks. Returns
        whether it was queued: ``False`` when the operator left the setting empty."""
        result = await self._ctx.call(
            "chats.turn", target=target, text=text, context=context or {}
        )
        return bool(result["queued"])


class CoreInfo(_Namespace):
    """Facts the Core shares about itself (capability ``core.info``)."""

    async def get(self) -> dict[str, Any]:
        """``{"synth_name", "capabilities": {name: True}, "media_quota_bytes", "in_container",
        "location", "time_zone"}``: ``media_quota_bytes`` is the room the Core keeps for the
        files people send (all interfaces together; ``0`` accepts none, ``None`` when the
        Core does not say),
        ``location`` is the place name the prompt states (``""`` when none is set) and
        ``time_zone`` an IANA name."""
        return dict(await self._ctx.call("core.info"))


class Avatar(_Namespace):
    """The synth avatar. It belongs to the Core; any extension may read it and stay in
    sync with it (capability ``avatar``; following changes also needs ``events``)."""

    async def get(self) -> dict[str, Any] | None:
        """``{"version", "mime", "image"}`` (``image`` is the PNG in base64), or
        ``None`` when none is set."""
        result = dict(await self._ctx.call("avatar.get"))
        return result if result.get("available") else None

    async def sync(
        self, handler: Callable[[bytes | None, str | None], Awaitable[Any] | Any]
    ) -> None:
        """Keep a copy in sync. ``handler(png_or_None, version)`` is called now with the
        current avatar and again every time it changes; ``None`` bytes mean it was
        removed. Subscribing needs the ``events`` capability."""

        async def apply() -> None:
            current = await self.get()
            image = base64.b64decode(current["image"]) if current else None
            result = handler(image, current["version"] if current else None)
            if asyncio.iscoroutine(result):
                await result

        async def on_event(_topic: str, _payload: Any) -> None:
            await apply()

        await self._ctx.events.subscribe("core.avatar.changed", on_event)
        await apply()


class Calls(_Namespace):
    """Carry the sound and the picture of calls; the Core runs the call itself.

    Register the interface with the ``call`` capability, then :meth:`provider`. A call
    that begins on the platform is :meth:`open`; what the caller says goes in with
    :meth:`audio`; the Core asks you to play its replies with :meth:`on_play`.
    """

    async def provider(
        self, interface_id: str, video: bool = False, stream: bool = False
    ) -> None:
        """Announce that ``interface_id`` hosts calls (``video``: it can carry the
        SyntH's face; ``stream``: it can play audio as it arrives, which a Live engine's
        voice needs, see :meth:`on_stream`)."""
        await self._ctx.call(
            "calls.provider", interface_id=interface_id, video=video, stream=stream
        )

    async def open(
        self,
        path: str,
        user_id: str,
        *,
        kind: str = "audio",
        languages: list[str] | None = None,
    ) -> dict[str, Any]:
        """A call began. Returns ``{"call_id", "kind", "degraded", "video", "mode"}``
        where ``video`` is ``{"fps", "width", "height"}`` when the face can be shown and
        ``mode`` is ``"classic"`` (the Core answers with turns and :meth:`on_play`) or
        ``"live"`` (a Live engine holds the call: play what :meth:`on_stream` gives you
        and drop it on :meth:`on_flush`; keep sending :meth:`audio`). The answering tone
        arrives as an :meth:`on_play` request *before* this returns, so keep the play
        handler free to run while you wait."""
        params: dict[str, Any] = {
            "path": path,
            "user_id": str(user_id),
            "kind": kind,
        }
        if languages:
            params["languages"] = languages
        return dict(await self._ctx.call("calls.open", **params))

    async def audio(
        self,
        call_id: str,
        pcm: bytes,
        *,
        rate: int = 16000,
        channels: int = 1,
        speaker_id: str = "",
        speaker_name: str = "",
    ) -> None:
        """What the caller says: raw 16-bit PCM. Send chunks of about 100 ms."""
        await self._ctx.call(
            "calls.audio",
            call_id=call_id,
            pcm=base64.b64encode(pcm).decode("ascii"),
            rate=rate,
            channels=channels,
            speaker_id=speaker_id,
            speaker_name=speaker_name,
        )

    async def video_frame(self, call_id: str) -> dict[str, Any] | None:
        """The newest frame of the SyntH's face as ``{"seq", "width", "height",
        "frame"}`` (``frame`` is planar I420 bytes), or ``None`` for none yet."""
        result = dict(await self._ctx.call("calls.video_frame", call_id=call_id))
        if not result.get("available"):
            return None
        result["frame"] = base64.b64decode(result["frame"])
        return result

    async def end(self, call_id: str) -> bool:
        """The call is over on the platform."""
        return bool((await self._ctx.call("calls.end", call_id=call_id))["ended"])

    def on_play(
        self,
        handler: Callable[
            [str, str, str | None, Path, bool, dict[str, int] | None],
            Awaitable[Any] | Any,
        ],
    ) -> None:
        """Play a file into a call. ``handler(interface_id, call_id, user_id, path,
        speech, video)`` returns the seconds it will take (a number). ``video`` is
        ``{"fps", "width", "height"}`` when the call carries the SyntH's face. ``path``
        is a private copy readable by you and **deleted when the handler returns**: copy
        it if the playback needs the file afterwards. Start playing and return: do not
        wait for the end."""

        async def adapter(params: dict[str, Any]) -> Any:
            result: Any = handler(
                str(params.get("interface_id", "")),
                str(params.get("call_id", "")),
                params.get("user_id"),
                Path(str(params.get("path", ""))),
                bool(params.get("speech")),
                params.get("video"),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return {"seconds": float(cast(float, result) if result else 0.0)}

        self._ctx.handle("call.play", adapter)

    def on_stream(
        self, handler: Callable[[str, str, bytes, int], Awaitable[Any] | Any]
    ) -> None:
        """The model's voice in a ``"live"`` call: ``handler(interface_id, call_id, pcm,
        rate)`` with raw 16-bit mono PCM. Chunks arrive in order; queue each one after the
        last and return at once. Register the interface with ``stream=True``."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")),
                str(params.get("call_id", "")),
                base64.b64decode(str(params.get("pcm", ""))),
                int(params.get("rate") or 24000),
            )
            if asyncio.iscoroutine(result):
                await result
            return {}

        self._ctx.handle("call.stream", adapter)

    def on_flush(self, handler: Callable[[str, str], Awaitable[Any] | Any]) -> None:
        """The caller spoke over the model: ``handler(interface_id, call_id)`` drops
        every chunk of :meth:`on_stream` queued but not yet played."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")), str(params.get("call_id", ""))
            )
            if asyncio.iscoroutine(result):
                await result
            return {}

        self._ctx.handle("call.flush", adapter)

    def on_ended(
        self, handler: Callable[[str, str, str | None], Awaitable[Any] | Any]
    ) -> None:
        """The Core ended a call: ``handler(interface_id, call_id, user_id)``. Leave
        the call on the platform."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")),
                str(params.get("call_id", "")),
                params.get("user_id"),
            )
            if asyncio.iscoroutine(result):
                await result
            return {}

        self._ctx.handle("call.ended", adapter)

    def on_video_lost(self, handler: Callable[[str], Awaitable[Any] | Any]) -> None:
        """The SyntH's face is no longer available for ``call_id``: stop sending
        video, the call goes on as audio."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(str(params.get("call_id", "")))
            if asyncio.iscoroutine(result):
                await result
            return {}

        self._ctx.handle("call.video_lost", adapter)


class Live(_Namespace):
    """The Live engine you provide (``provides.engines = ["live"]``, capability
    ``live.provider``). See :mod:`synth_sdk.live`."""

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._engine: Any = None
        self._sessions: dict[str, LiveSession] = {}

    async def serve(self, name: str, engine: LiveEngine) -> None:
        """Offer ``engine`` to the Core under ``name`` (a lowercase identifier)."""
        self._engine = engine
        self._ctx.handle("live.open", self._open)
        self._ctx.handle("live.audio", self._audio)
        self._ctx.handle("live.text", self._text)
        self._ctx.handle("live.tool_result", self._tool_result)
        self._ctx.handle("live.close", self._close)
        await self._ctx.call(
            "live.provider",
            name=name,
            label=engine.label or name,
            input_rate=engine.input_rate,
            output_rate=engine.output_rate,
            max_session_seconds=engine.max_session_seconds,
        )

    async def _emit(self, method: str, params: dict[str, Any]) -> None:
        await self._ctx.call(method, **params)

    async def _open(self, params: dict[str, Any]) -> Any:
        session = LiveSession(
            session_id=str(params.get("session_id", "")),
            system_instruction=str(params.get("system_instruction", "")),
            tools=list(params.get("tools") or []),
            voice=str(params.get("voice", "")),
            language=str(params.get("language", "")),
            resume_handle=params.get("resume_handle"),
            options=dict(params.get("options") or {}),
            _emit=self._emit,
        )
        self._sessions[session.session_id] = session
        try:
            await self._engine.open(session)
        except Exception as exc:  # noqa: BLE001 - the Core falls back to the classic call
            self._sessions.pop(session.session_id, None)
            raise RpcError(
                ErrorCode.SERVER_ERROR, str(exc)[:200] or "could not open"
            ) from exc
        return {"ok": True}

    async def _audio(self, params: dict[str, Any]) -> Any:
        session_id = str(params.get("session_id", ""))
        if session_id in self._sessions:
            await self._engine.audio(
                session_id,
                base64.b64decode(str(params.get("pcm", ""))),
                int(params.get("rate") or 16000),
            )

    async def _text(self, params: dict[str, Any]) -> Any:
        session_id = str(params.get("session_id", ""))
        if session_id in self._sessions:
            await self._engine.text(
                session_id,
                str(params.get("text", "")),
                str(params.get("kind", "context")),
            )
        return {}

    async def _tool_result(self, params: dict[str, Any]) -> Any:
        session_id = str(params.get("session_id", ""))
        if session_id in self._sessions:
            await self._engine.tool_result(
                session_id,
                str(params.get("call_id", "")),
                str(params.get("name", "")),
                dict(params.get("result") or {}),
            )
        return {}

    async def _close(self, params: dict[str, Any]) -> Any:
        session_id = str(params.get("session_id", ""))
        if self._sessions.pop(session_id, None) is not None:
            await self._engine.close(session_id)
        return {}


class Panels(_Namespace):
    """Setup panels the Core draws for you (see ``core.extensions.panels``)."""

    async def set(self, interface_id: str, panel: str, state: dict[str, Any]) -> None:
        """Show or update a panel on one of your interfaces. ``state`` is data only:
        ``{"title", "blocks": [{"type": "text|error|form|button", ...}]}``."""
        await self._ctx.call(
            "panels.set", interface_id=interface_id, panel=panel, state=state
        )

    def on_action(
        self,
        handler: Callable[[str, str, str, dict[str, str]], Awaitable[Any] | Any],
    ) -> None:
        """The person pressed a button or sent a form. ``handler(interface_id,
        panel, action, values)`` returns ``{"ok": bool, "error": str}`` (and calls
        :meth:`set` with the next state). ``values`` can hold a code or a password:
        never log them."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("interface_id", "")),
                str(params.get("panel", "")),
                str(params.get("action", "")),
                dict(params.get("values") or {}),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return result if isinstance(result, dict) else {"ok": True}

        self._ctx.handle("panel.action", adapter)


class Commands(_Namespace):
    """Slash commands you add (capability ``commands.register``).

    ``register`` announces one command; the Core answers it on every interface (for the
    operator only) and lists it in ``/help``. Running it calls your handler with the words
    after the name, and the text you return is the reply."""

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._handlers: dict[str, Callable[..., Awaitable[Any] | Any]] = {}

    async def register(
        self,
        name: str,
        handler: Callable[..., Awaitable[Any] | Any],
        *,
        usage: str = "",
        description: str = "",
    ) -> None:
        """Add ``/name``. ``handler(*args)`` gets the words after the command and returns the
        reply text; if it also takes an ``interface_path`` keyword it is given the Interface
        Path of the chat the command was typed in (``""`` when unknown). A name the Core or
        another extension already uses is refused."""
        if not self._handlers:
            self._ctx.handle("command.run", self._run)
        await self._ctx.call(
            "commands.register", name=name, usage=usage, description=description
        )
        self._handlers[name] = handler

    async def unregister(self, name: str) -> None:
        """Remove one of your commands."""
        await self._ctx.call("commands.unregister", name=name)
        self._handlers.pop(name, None)

    async def _run(self, params: dict[str, Any]) -> Any:
        handler = self._handlers.get(str(params.get("name", "")))
        if handler is None:
            return {"text": ""}
        extra: dict[str, Any] = {}
        try:
            if "interface_path" in inspect.signature(handler).parameters:
                extra["interface_path"] = str(params.get("interface_path") or "")
        except (TypeError, ValueError):
            pass
        result = handler(*[str(a) for a in params.get("args") or []], **extra)
        if asyncio.iscoroutine(result):
            result = await result
        return {"text": result if isinstance(result, str) else ""}


class Turns(_Namespace):
    """Turns you start yourself (capability ``turns.request``)."""

    async def request(
        self,
        interface_id: str,
        path: str,
        text: str,
        *,
        allowed_actions: list[str],
        sender_name: str = "",
        priority: str = "low",
        context: dict[str, Any] | None = None,
        history_recent_max: int = 0,
    ) -> None:
        """Ask the model to run one background turn on one of your interfaces.

        ``text`` is what it is asked; ``allowed_actions`` the actions of this interface
        it may answer with (at least one); ``priority`` is ``background``, ``low``,
        ``ambient``, ``general`` or ``elevated``. ``context`` (small JSON) comes back
        to your :meth:`Interfaces.on_action` handler when the model answers. The turn
        is not written to the chat history."""
        await self._ctx.call(
            "turns.request",
            interface_id=interface_id,
            path=path,
            text=text,
            allowed_actions=allowed_actions,
            sender_name=sender_name,
            priority=priority,
            context=context or {},
            history_recent_max=history_recent_max,
        )


class Voice(_Namespace):
    """The synth's voice (capabilities ``voice.synthesize`` and ``voice.play``)."""

    async def synthesize(self, text: str, engine: str = "") -> Path | None:
        """Speak ``text`` and get the audio as a file in your data directory, or
        ``None`` when no engine could make it. The Core removes it within an hour."""
        result = await self._ctx.call(
            "voice.synthesize", _timeout=95.0, text=text, engine=engine
        )
        if not result.get("available"):
            return None
        return Path(str(result["path"]))

    async def transcribe(
        self, path: Path | str, mime_type: str = ""
    ) -> dict[str, Any] | None:
        """Read a recording of yours (a file in your data directory) with the hearing engine the
        person chose. ``{"text", "language"}``, or ``None`` when nothing could hear it
        (capability ``voice.transcribe``)."""
        result = await self._ctx.call(
            "voice.transcribe", _timeout=125.0, path=str(path), mime_type=mime_type
        )
        if not result.get("available"):
            return None
        return {"text": str(result["text"]), "language": result.get("language")}

    async def play(self, path: Path | str, text: str = "", engine: str = "") -> bool:
        """Make the avatar speak a clip of yours (a file in your data directory) on the
        stage, with lip-sync. Whether anyone received it."""
        result = await self._ctx.call(
            "voice.play", _timeout=35.0, path=str(path), text=text, engine=engine
        )
        return bool(result.get("delivered"))


class Recon(_Namespace):
    """Questions you added to the Recon step (``[[provides.recon]]``)."""

    def on_contribute(
        self,
        handler: Callable[
            [str, Any, str, str], Awaitable[list[dict[str, Any]]] | list[dict[str, Any]]
        ],
    ) -> None:
        """Answer the Core when the model has answered one of your questions.

        ``handler(key, answer, text, interface_path)`` returns a list of
        ``{"content": str}`` snippets to put into the prompt (a few, short), or
        ``[]``. It runs on the turn's critical path: answer within a few seconds."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("key", "")),
                params.get("answer"),
                str(params.get("text", "")),
                str(params.get("interface_path", "")),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return result if isinstance(result, list) else []

        self._ctx.handle("recon.contribute", adapter)

    def on_instruction(
        self,
        handler: Callable[
            [dict[str, Any]],
            Awaitable[dict[str, Any] | tuple[bool, str]]
            | dict[str, Any]
            | tuple[bool, str],
        ],
    ) -> None:
        """Tailor your recon question for one turn, or skip it for that turn.

        ``handler(turn)`` receives the turn snapshot (``interface_path``, ``text``,
        ``chat_kind``, ``owner``, ``beat``, ``sender_id``, ...; ``text`` is empty unless
        the manifest sets ``permissions.reads_text = true``) and returns
        ``{"eligible": bool, "instruction": str}``.  Return ``eligible=False`` to leave
        your question out of the combined Recon call (for example on a group chat or
        when your feature is off), or a dynamic ``instruction`` that embeds state the
        model must see (the manifest's static question is the fallback).  The Core
        bounds the call; a failure keeps the static question.  This hook is sensitive:
        it receives turn metadata and, with ``reads_text``, message text."""

        async def adapter(params: dict[str, Any]) -> dict[str, Any]:
            result = handler(dict(params.get("turn") or {}))
            if asyncio.iscoroutine(result):
                result = await result
            if isinstance(result, dict):
                return {
                    "eligible": bool(result.get("eligible", True)),
                    "instruction": str(result.get("instruction") or ""),
                }
            if isinstance(result, tuple) and len(result) == 2:
                return {
                    "eligible": bool(result[0]),
                    "instruction": str(result[1] or ""),
                }
            return {}

        self._ctx.handle("recon.instruction", adapter)


class Prompt(_Namespace):
    """Per-turn prompt blocks you contribute (capability ``prompt.contribute``)."""

    def on_contribute(
        self,
        handler: Callable[
            [dict[str, Any]], Awaitable[list[dict[str, Any]]] | list[dict[str, Any]]
        ],
    ) -> None:
        """``handler(turn)`` returns a short list of blocks for this turn.

        Each block is ``{"slot": "scene", "text": "..."}`` (becomes the context note,
        rendered in the current-turn Reality Anchor only, not in the system context) or
        ``{"slot": "current_turn", "label": "...", "end": "...", "text": "..."}``
        (held out of the system context and rendered in the current user turn only,
        and only when the Core verifies the turn is a private chat with the interface
        owner; the Core gates again, fail closed).  Return ``[]`` when your block does
        not apply.  The call sits on the critical path and is bounded, and is skipped
        on internal beats.  ``turn["text"]`` is empty unless the manifest sets
        ``permissions.reads_text = true``; this capability is sensitive.
        """

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(dict(params.get("turn") or {}))
            if asyncio.iscoroutine(result):
                result = await result
            return result if isinstance(result, list) else []

        self._ctx.handle("prompt.contribute", adapter)


class Debrief(_Namespace):
    """The post-turn debrief hook (capability ``debrief.contribute``)."""

    def on_contribute(
        self,
        handler: Callable[[dict[str, Any]], Awaitable[Any] | Any],
    ) -> None:
        """``handler(payload)`` runs after the actions of a turn have run.

        ``payload`` carries ``turn`` (the same snapshot as ``prompt.contribute``),
        ``replies`` (the message texts actually delivered to the turn's chat; empty
        unless the manifest sets ``permissions.reads_text = true``),
        ``cortex_scope`` (``"trainer"``, ``"grillo"``, ``"vessel"`` or ``""``),
        ``processed_actions`` and ``failed_actions`` (action names).  The return value
        is ignored.  The call is bounded (30 s); work that needs a model call can use
        ``await ctx.model.complete(...)``.  This capability is sensitive."""

        async def adapter(params: dict[str, Any]) -> None:
            result = handler(dict(params))
            if asyncio.iscoroutine(result):
                await result
            return None

        self._ctx.handle("debrief.contribute", adapter)


class Model(_Namespace):
    """One bounded model call on the active cortex engine (capability ``model.complete``)."""

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        max_tokens: int = 512,
        timeout: float = 10.0,
        scope: str = "",
    ) -> str:
        """Run a raw chat completion and return its text.

        ``messages`` is ``[{"role": "system"|"user"|"assistant", "content": "..."}]``
        (at most 12 messages, 16000 characters total).  ``scope`` picks the cortex
        scope (``""`` base, ``"trainer"``, ``"grillo"``, ``"vessel"``); pass the
        ``cortex_scope`` from ``debrief.contribute`` to stay on the turn's engine.
        Rate-limited per extension; the call times out on ``timeout`` seconds."""
        reply = await self._ctx.call(
            "model.complete",
            _timeout=float(timeout) + 5.0,
            messages=messages,
            max_tokens=int(max_tokens),
            timeout=float(timeout),
            scope=str(scope or ""),
        )
        if isinstance(reply, dict):
            return str(reply.get("text", ""))
        return str(reply or "")


class Protocols(_Namespace):
    """Wire protocols you provide for external endpoints (``[[provides.protocols]]``)."""

    def on_request(
        self,
        handler: Callable[
            [str, str, dict[str, Any], str, dict[str, Any]], Awaitable[Any] | Any
        ],
    ) -> None:
        """Answer the Core's operations on an endpoint that uses one of your protocols.

        ``handler(protocol, op, endpoint, api_key, args)`` returns the result as JSON:

        * ``chat`` (``messages``, ``model``, ``kwargs``): ``{"content", "model",
          "finish_reason", "usage"}``;
        * ``models``: a list of ``{"id", "name", "owned_by", "capabilities",
          "model_type", "input_modalities", "output_modalities", "languages"}``;
        * ``capabilities`` (``models``): ``{"cortex": bool, "vox": bool, ...}``;
        * ``health``: ``true``/``false``; ``ping`` (``model``, ``timeout``, ``models``):
          ``{"ok", "text"}``;
        * ``tts`` (``text``, ``voice``, ``kwargs``): ``{"path": <file in your data
          directory>}`` (the Core reads and deletes it); ``stt`` (``path``, ``mime_type``)
          and ``vision`` (``path``, ``mime_type``, ``prompt``): ``{"text"}`` (the path is
          a file the Core staged for you);
        * ``list_speakers``, ``fetch_model_detail`` (``model_id``),
          ``parse_model_id_from_url`` (``url``): extras a voice picker uses.

        ``endpoint`` is ``{"name", "base_url", "default_model", "extra_config"}`` and
        ``api_key`` the endpoint's decrypted key. Raise to report a failure."""

        async def adapter(params: dict[str, Any]) -> Any:
            result = handler(
                str(params.get("protocol", "")),
                str(params.get("op", "")),
                dict(params.get("endpoint") or {}),
                str(params.get("api_key", "")),
                dict(params.get("args") or {}),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return result

        self._ctx.handle("protocol.request", adapter)


class Karada(_Namespace):
    """What the avatar is doing (capabilities ``karada.subscribe`` and ``karada.presence``):
    for an extension that draws or carries her somewhere else."""

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._worker: asyncio.Future[None] | None = None

    def on_frame(
        self, handler: Callable[[str, dict[str, Any]], Awaitable[None] | None]
    ) -> None:
        """``handler(kind, payload)`` for each frame Karada broadcasts once you subscribed.
        ``kind`` is ``animation``, ``audio``, ``face``, ``model``, ``expression``, ``presence``
        or ``direct``; ``payload`` is Karada's own, unchanged (audio carries a URL, never bytes).
        Frames are handed to you one at a time, in the order Karada sent them."""
        frames: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()

        async def worker() -> None:
            while True:
                kind, payload = await frames.get()
                try:
                    result = handler(kind, payload)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:  # noqa: BLE001 - one bad frame must not end the stream
                    traceback.print_exc(file=sys.stderr)

        async def adapter(params: dict[str, Any]) -> None:
            if self._worker is None or self._worker.done():
                self._worker = asyncio.ensure_future(worker())
            frames.put_nowait(
                (str(params.get("kind", "")), dict(params.get("payload") or {}))
            )

        self._ctx.handle("karada.frame", adapter)

    async def subscribe(self) -> dict[str, Any]:
        """Start receiving frames. Returns what to catch up with:
        ``{"animation": {...}, "presence": "summon" | None}``."""
        return dict(await self._ctx.call("karada.subscribe"))

    async def unsubscribe(self) -> bool:
        """Stop receiving frames. Whether you were subscribed."""
        return bool((await self._ctx.call("karada.unsubscribe")).get("unsubscribed"))

    async def state(self) -> dict[str, Any]:
        """What the avatar does now (the same as :meth:`subscribe` returns)."""
        return dict(await self._ctx.call("karada.state"))

    async def set_presence(self, state: str | None) -> str | None:
        """Say she is arriving in a world (``"summon"``) or leaving it (``None``: only a
        presence you set yourself). Returns the presence now."""
        result = await self._ctx.call("karada.presence", state=state)
        return result.get("presence")


class Vessels(_Namespace):
    """Rift Vessel connectors you provide (``[[provides.vessels]]``, capability
    ``vessel.connector``). See :mod:`synth_sdk.vessel`."""

    #: How often the snapshot is compared with the last one pushed while connected.
    POLL_SECONDS = 1.0

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx)
        self._connectors: dict[str, Any] = {}
        self._last: dict[str, dict[str, Any]] = {}
        self._pollers: dict[str, asyncio.Task[None]] = {}

    def serve(self, name: str, connector: Any) -> None:
        """Give the Vessel the connector ``name`` (declared in the manifest)."""
        self._connectors[name] = connector
        connector._changed = lambda: self._push_soon(name)
        self._ctx.handle("vessel.call", self._call)

    async def perceive(self, name: str, event: dict[str, Any]) -> bool:
        """Report something that happened in the world: ``{"event_type", "summary",
        "actor", "salience", "data"}``. Whether the Vessel took it (it ignores events
        while the connector is not connected)."""
        result = await self._ctx.call("vessel.perceive", name=name, event=event)
        return bool(result.get("accepted"))

    async def enter(self, name: str) -> dict[str, Any]:
        """Let her into your world when it is the world that opens the door (a client that
        connected to her): the Vessel opens the session and calls your connector's ``connect``.
        Returns ``{"ok", "detail", "session_id"}``. A connection that only drops is not a
        leave: say it with ``is_connected = False`` and the Vessel keeps the session for its
        grace period."""
        return dict(await self._ctx.call("vessel.enter", name=name))

    async def leave(self, name: str) -> dict[str, Any]:
        """End the visit on purpose (the player sent her back): the recap is written once."""
        return dict(await self._ctx.call("vessel.leave", name=name))

    async def describe_body(
        self, name: str, wanted_animations: list[str] | None = None
    ) -> dict[str, Any]:
        """Her body as a world draws it: model, the animations of her skin you ask for, what
        her skin lacks."""
        return dict(
            await self._ctx.call(
                "vessel.describe_body", name=name, wanted_animations=wanted_animations
            )
        )

    async def forget_chat(self, name: str) -> bool:
        """The player asked her to forget the chat of your world: clear what the Vessel
        remembers of it. Returns whether something was cleared."""
        got = await self._ctx.call("vessel.forget_chat", name=name)
        return bool(got.get("cleared"))

    async def activity(self, name: str, session_id: str) -> list[dict[str, Any]]:
        """What happened in one visit to your world, oldest first: the Vessel's log of it
        (``{"event_type", "summary", "metadata", "created_at"}``), to match what she did by id."""
        got = await self._ctx.call("vessel.activity", name=name, session_id=session_id)
        return [dict(r) for r in got.get("rows", [])]

    async def settings(self, name: str) -> dict[str, Any]:
        """The Vessel's own settings (``VESSEL_*``: self-preservation, bases, quests...) that any
        world's connector may follow, as the operator set them. Read only."""
        got = await self._ctx.call("vessel.settings", name=name)
        return dict(got.get("values", {}))

    async def supersede_beats(self, name: str) -> None:
        """Drop the autonomous beats of your world that are still waiting (a goal was just set:
        they were built against a world that has moved on)."""
        await self._ctx.call("vessel.supersede_beats", name=name)

    async def busy(self, name: str, seconds: float, verb: str) -> None:
        """Say how long ``verb`` kept her body busy (the Vessel's pacing statistics)."""
        await self._ctx.call("vessel.busy", name=name, seconds=seconds, verb=verb)

    async def push_state(self, name: str) -> None:
        """Send the Core the answers it gives without asking, if they changed."""
        connector = self._connectors.get(name)
        if connector is None:
            return
        snapshot = json.loads(json.dumps(connector.snapshot(), default=str))
        if snapshot == self._last.get(name):
            return
        self._last[name] = snapshot
        await self._ctx.call("vessel.state", name=name, state=snapshot)

    def _push_soon(self, name: str) -> None:
        async def run() -> None:
            try:
                await self.push_state(name)
            except RpcError:
                pass

        task = asyncio.ensure_future(run())
        self._ctx._background.add(task)
        task.add_done_callback(self._ctx._background.discard)

    async def _poll(self, name: str) -> None:
        while not self._ctx.stopping.is_set():
            await asyncio.sleep(self.POLL_SECONDS)
            try:
                await self.push_state(name)
            except RpcError:
                continue

    def _start_polling(self, name: str) -> None:
        if name not in self._pollers or self._pollers[name].done():
            self._pollers[name] = asyncio.ensure_future(self._poll(name))

    def _stop_polling(self, name: str) -> None:
        task = self._pollers.pop(name, None)
        if task is not None:
            task.cancel()

    async def _call(self, params: dict[str, Any]) -> Any:
        name = str(params.get("name", ""))
        method = str(params.get("method", ""))
        args = dict(params.get("args") or {})
        connector = self._connectors.get(name)
        if connector is None:
            raise RpcError(ErrorCode.INVALID_PARAMS, f"no connector {name!r}")
        if method == "connect":

            async def emit(event: dict[str, Any]) -> bool:
                return await self.perceive(name, event)

            connector._emit = emit
            ok = bool(await connector.connect(dict(args.get("settings") or {}), emit))
            if ok:
                self._start_polling(name)
            await self.push_state(name)
            return {
                "ok": ok,
                "error": connector.last_error,
                "state": self._last.get(name, {}),
            }
        if method == "disconnect":
            self._stop_polling(name)
            await connector.disconnect()
            await self.push_state(name)
            return None
        fn = getattr(connector, method, None)
        if fn is None or method.startswith("_"):
            raise RpcError(ErrorCode.METHOD_NOT_FOUND, f"{method} is not supported")
        if method in {
            "evaluate_goal_completion",
            "evaluate_goal_completion_from_history",
            "complete_active_goal",
        }:
            result = fn(*list(args.get("args") or []), **dict(args.get("kwargs") or {}))
        else:
            result = fn(**args)
        if asyncio.iscoroutine(result):
            result = await result
        try:
            await self.push_state(name)
        except RpcError:
            pass
        if is_dataclass(result) and not isinstance(result, type):
            return asdict(result)
        return result


class Goals(_Namespace):
    """What she wants to do in the world of a connector you declared (capability
    ``goals.manage``). The aims are the Core's Goals plugin's and the Rift Vessel needs that
    plugin, so while you serve a connector it is there. Every call names the connector (and
    optionally a ``world`` inside it) and answers ``{"status": "ok", "goal": {...}}`` or
    ``{"status": "error", "message": ...}``: a refusal such as ``no_active_goal`` is an answer,
    not an exception. A goal has ``description``, ``note``, ``steps``, ``current_step``,
    ``current_step_text``, ``steps_total``, ``destination``, ``target`` and ``status``."""

    async def _ask(
        self, method: str, name: str, world: str | None, **fields: Any
    ) -> Any:
        # An absent world is left out, never sent as null: the gateway checks the type of
        # every parameter that is present, so ``world=None`` was refused on every call.
        given: dict[str, Any] = {"world": world, **fields}
        return await self._ctx.call(
            method, name=name, **{k: v for k, v in given.items() if v is not None}
        )

    async def active(
        self, name: str, world: str | None = None
    ) -> dict[str, Any] | None:
        """The aim she has now, or ``None``."""
        goal = (await self._ask("goals.active", name, world)).get("goal")
        return dict(goal) if isinstance(goal, dict) else None

    async def recent(
        self, name: str, world: str | None = None, limit: int = 10
    ) -> list[dict[str, Any]]:
        """Her recent aims, newest first, whatever their status (``goals.list``)."""
        found = (await self._ask("goals.list", name, world, limit=limit)).get("goals")
        return [dict(g) for g in found or [] if isinstance(g, dict)]

    async def add(
        self,
        name: str,
        description: str,
        *,
        world: str | None = None,
        note: str | None = None,
        steps: list[str] | None = None,
        session_id: str | None = None,
        destination: dict[str, float] | None = None,
        target_kind: str | None = None,
        target_name: str | None = None,
    ) -> dict[str, Any]:
        """Adopt a new aim in her own words; the previous one of that world is let go. It may
        already say where the body heads (a coordinate, or a block / entity)."""
        return dict(
            await self._ask(
                "goals.add",
                name,
                world,
                description=description,
                note=note,
                steps=steps,
                session_id=session_id,
                destination=destination,
                target_kind=target_kind,
                target_name=target_name,
            )
        )

    async def note(
        self, name: str, note: str, *, world: str | None = None
    ) -> dict[str, Any]:
        """How the aim is going, in her words."""
        return dict(await self._ask("goals.note", name, world, note=note))

    async def complete(
        self, name: str, *, world: str | None = None, note: str | None = None
    ) -> dict[str, Any]:
        """The aim is done."""
        return dict(await self._ask("goals.complete", name, world, note=note))

    async def abandon(
        self, name: str, *, world: str | None = None, note: str | None = None
    ) -> dict[str, Any]:
        """She lost interest or changed her mind."""
        return dict(await self._ask("goals.abandon", name, world, note=note))

    async def retarget(
        self,
        name: str,
        *,
        world: str | None = None,
        destination: dict[str, float] | None = None,
        target_kind: str | None = None,
        target_name: str | None = None,
    ) -> dict[str, Any]:
        """Re-aim where the body heads: a coordinate (``{"x", "z"}``), or a block / entity."""
        return dict(
            await self._ask(
                "goals.retarget",
                name,
                world,
                destination=destination,
                target_kind=target_kind,
                target_name=target_name,
            )
        )

    async def add_step(
        self,
        name: str,
        text: str,
        *,
        world: str | None = None,
        position: int | None = None,
    ) -> dict[str, Any]:
        """Add a step to the plan: at the end, or at ``position`` (not behind the current one)."""
        return dict(
            await self._ask("goals.add_step", name, world, text=text, position=position)
        )

    async def complete_step(
        self, name: str, *, world: str | None = None, note: str | None = None
    ) -> dict[str, Any]:
        """The current step is done. Completing the last one completes the aim
        (``completed`` is then true in the answer)."""
        return dict(await self._ask("goals.complete_step", name, world, note=note))

    async def set_plan(
        self, name: str, steps: list[str], *, world: str | None = None
    ) -> dict[str, Any]:
        """Replace her whole plan; she starts again from the first step."""
        return dict(await self._ask("goals.set_plan", name, world, steps=steps))

    async def set_step(
        self, name: str, index: int, *, world: str | None = None
    ) -> dict[str, Any]:
        """Move her to a step of her plan (0-based); past the last one completes the aim."""
        return dict(await self._ask("goals.set_step", name, world, index=index))

    async def remove_step(
        self, name: str, index: int, *, world: str | None = None
    ) -> dict[str, Any]:
        """Drop a step that is not done yet (0-based)."""
        return dict(await self._ask("goals.remove_step", name, world, index=index))


class Bases(_Namespace):
    """The bases of the world of a connector you declared (capability ``bases.manage``): a place she
    chose to build up, shelter in or respawn at. The Rift Vessel keeps them for every world; every
    call names the connector (and optionally a ``world`` inside it). A base is
    ``{"id", "name", "kind", "anchor": {x, y, z}, "box": {x1..z2}, "note", "status"}``; the calls
    answer ``{"status": "ok", ...}`` or ``{"status": "error", "message": ...}``."""

    async def _ask(
        self, method: str, name: str, world: str | None, **fields: Any
    ) -> Any:
        # An absent world is left out, never sent as null: the gateway checks the type of
        # every parameter that is present, so ``world=None`` was refused on every call.
        given: dict[str, Any] = {"world": world, **fields}
        return await self._ctx.call(
            method, name=name, **{k: v for k, v in given.items() if v is not None}
        )

    async def all(
        self, name: str, world: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        """The active bases, newest first."""
        got = await self._ask("bases.list", name, world, limit=limit)
        return [dict(b) for b in got.get("bases", [])]

    async def nearest(
        self, name: str, position: dict[str, float], world: str | None = None
    ) -> dict[str, Any] | None:
        """The active base nearest ``position`` (with its ``distance``), or ``None``."""
        found = (await self._ask("bases.nearest", name, world, position=position)).get(
            "base"
        )
        return dict(found) if isinstance(found, dict) else None

    async def set(
        self,
        name: str,
        base_name: str,
        *,
        world: str | None = None,
        anchor: dict[str, float] | None = None,
        box: dict[str, float] | None = None,
        kind: str | None = None,
        note: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Register a base, or re-register the one of the same ``base_name``."""
        return dict(
            await self._ask(
                "bases.set",
                name,
                world,
                base_name=base_name,
                anchor=anchor,
                box=box,
                kind=kind,
                note=note,
                session_id=session_id,
            )
        )

    async def update(
        self,
        name: str,
        base_id: int,
        *,
        world: str | None = None,
        anchor: dict[str, float] | None = None,
        box: dict[str, float] | None = None,
        kind: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Change what is given of a base; ``{"updated_count": 0}`` for one of another world."""
        return dict(
            await self._ask(
                "bases.update",
                name,
                world,
                base_id=base_id,
                anchor=anchor,
                box=box,
                kind=kind,
                note=note,
            )
        )

    async def abandon(
        self, name: str, base_id: int, *, world: str | None = None
    ) -> dict[str, Any]:
        """Retire a base without deleting it."""
        return dict(await self._ask("bases.abandon", name, world, base_id=base_id))

    async def delete(
        self, name: str, base_id: int, *, world: str | None = None
    ) -> dict[str, Any]:
        """Delete a base."""
        return dict(await self._ask("bases.delete", name, world, base_id=base_id))


class Quests(_Namespace):
    """The questline of the world of a connector you declared (capability ``quests.manage``). The
    Rift Vessel keeps the quests and their progress for every world; what the quests *are* is the
    adapter's. A quest is ``{"quest_id", "title", "description", "order_index", "objectives",
    "status", "progress"}``."""

    async def _ask(
        self, method: str, name: str, world: str | None, **fields: Any
    ) -> Any:
        # An absent world is left out, never sent as null: the gateway checks the type of
        # every parameter that is present, so ``world=None`` was refused on every call.
        given: dict[str, Any] = {"world": world, **fields}
        return await self._ctx.call(
            method, name=name, **{k: v for k, v in given.items() if v is not None}
        )

    async def register(
        self, name: str, quests: list[dict[str, Any]], *, world: str | None = None
    ) -> dict[str, Any]:
        """Register the questline; one already there is updated and keeps its progress."""
        return dict(await self._ask("quests.register", name, world, quests=quests))

    async def active(
        self, name: str, world: str | None = None
    ) -> dict[str, Any] | None:
        """The quest she is on, or ``None``."""
        found = (await self._ask("quests.active", name, world)).get("quest")
        return dict(found) if isinstance(found, dict) else None

    async def questline(
        self, name: str, world: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """The whole questline, in order."""
        got = await self._ask("quests.list", name, world, limit=limit)
        return [dict(q) for q in got.get("quests", [])]

    async def complete(
        self, name: str, quest_id: str, *, world: str | None = None
    ) -> dict[str, Any]:
        """A quest is done; the next one becomes the active one."""
        return dict(await self._ask("quests.complete", name, world, quest_id=quest_id))

    async def record_kill(
        self, name: str, mob_kind: str, *, world: str | None = None, amount: int = 1
    ) -> dict[str, Any]:
        """Count kills of a kind of creature against the active quest."""
        return dict(
            await self._ask(
                "quests.record_kill", name, world, mob_kind=mob_kind, amount=amount
            )
        )

    async def evaluate(
        self,
        name: str,
        *,
        world: str | None = None,
        inventory_counts: dict[str, int] | None = None,
        dimension: str | None = None,
        has_base: bool | None = None,
        has_bed: bool | None = None,
    ) -> dict[str, Any]:
        """Which objectives of the active quest these facts satisfy: ``{"complete", "satisfied", "pending"}``."""
        return dict(
            await self._ask(
                "quests.evaluate",
                name,
                world,
                inventory_counts=inventory_counts,
                dimension=dimension,
                has_base=has_base,
                has_bed=has_bed,
            )
        )


class Endpoints(_Namespace):
    """External endpoints you front (capability ``endpoints.manage``). Only names your
    manifest declares in ``provides.endpoints``, and never an endpoint that holds an
    API key."""

    async def get(self, name: str) -> dict[str, Any]:
        """``{"exists": False}`` or ``{"exists", "id", "base_url", "has_key"}``."""
        return dict(await self._ctx.call("endpoints.get", name=name))

    async def has_cortex(self) -> bool:
        """Whether the operator has an enabled endpoint that serves the cortex (a voice or
        hearing engine does not count)."""
        got = await self._ctx.call("endpoints.has_cortex")
        return bool(got.get("has_cortex"))

    async def add(
        self,
        name: str,
        base_url: str,
        *,
        display_label: str = "",
        protocol: str = "openai",
        extra_config: dict[str, Any] | None = None,
        subsystem_map: dict[str, bool] | None = None,
    ) -> int:
        """Create the endpoint and return its id. It must not exist yet (``get`` first).
        ``protocol`` is ``openai`` or a protocol this extension provides
        (``[[provides.protocols]]``); an engine that runs locally passes ``base_url=""``."""
        got = await self._ctx.call(
            "endpoints.add",
            name=name,
            base_url=base_url,
            display_label=display_label,
            protocol=protocol,
            extra_config=extra_config or {},
            subsystem_map=subsystem_map or {},
        )
        return int(got["id"])

    async def fill(self, name: str, extra_config: dict[str, Any]) -> list[str]:
        """Add the ``extra_config`` keys the endpoint lacks; keys the operator already set
        stay. Returns the keys added."""
        got = await self._ctx.call(
            "endpoints.fill", name=name, extra_config=extra_config
        )
        return [str(k) for k in got.get("added", [])]

    async def repoint(self, name: str, base_url: str) -> bool:
        """Change the base URL (to heal a known-stale one, not to override the operator).
        Returns whether it changed."""
        got = await self._ctx.call("endpoints.repoint", name=name, base_url=base_url)
        return bool(got.get("changed"))


@dataclass
class WebRequest:
    """An HTTP request the Core forwarded to you (under ``/x/<your id>/api/``)."""

    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None


@dataclass
class WebResponse:
    """Your answer. ``body`` may be bytes, text, or any JSON value (sent as JSON).
    Only ``content-type``, ``cache-control``, ``content-language``, ``etag`` and
    ``location`` headers are passed on: cookies are the Core's."""

    status: int = 200
    body: Any = b""
    headers: dict[str, str] = field(default_factory=dict)

    def _wire(self) -> dict[str, Any]:
        headers = {k.lower(): v for k, v in self.headers.items()}
        if isinstance(self.body, (bytes, bytearray)):
            data = bytes(self.body)
        elif isinstance(self.body, str):
            data = self.body.encode("utf-8")
            headers.setdefault("content-type", "text/plain; charset=utf-8")
        else:
            data = json.dumps(self.body, ensure_ascii=False).encode("utf-8")
            headers.setdefault("content-type", "application/json")
        return {
            "status": self.status,
            "headers": headers,
            "body": base64.b64encode(data).decode("ascii"),
        }


class Web(_Namespace):
    """Web content you add to the Core's server (capabilities ``web.static`` and
    ``web.routes``, declared in ``[provides.web]``)."""

    def on_request(
        self,
        handler: Callable[[WebRequest], Awaitable[WebResponse] | WebResponse],
    ) -> None:
        """Answer HTTP requests to ``/x/<your id>/api/...``. The Core has already
        checked the WebUI token; bodies are limited to about 600 kB each way."""

        async def adapter(params: dict[str, Any]) -> Any:
            request = WebRequest(
                method=str(params.get("method", "GET")),
                path=str(params.get("path", "")),
                query=dict(params.get("query") or {}),
                headers=dict(params.get("headers") or {}),
                body=base64.b64decode(params.get("body") or ""),
            )
            result = handler(request)
            if asyncio.iscoroutine(result):
                result = await result
            if not isinstance(result, WebResponse):
                raise TypeError("a web handler must return a WebResponse")
            return result._wire()

        self._ctx.handle("web.request", adapter)

    def on_websocket(
        self,
        on_open: Callable[[str, str, dict[str, str]], Awaitable[bool] | bool],
        on_message: Callable[[str, str | bytes], Awaitable[Any] | Any],
        on_closed: Callable[[str], Awaitable[Any] | Any] | None = None,
    ) -> None:
        """Serve WebSocket connections to ``/x/<your id>/ws/<path>`` (capability
        ``web.ws``, ``websockets = true``). ``on_open(conn_id, path, query)`` returns
        ``True`` to accept; ``on_message(conn_id, frame)`` gets ``str`` for a text frame
        and ``bytes`` for a binary one; ``on_closed(conn_id)`` runs when it ends. Answer
        with :meth:`ws_send` / :meth:`ws_close`."""

        async def opened(params: dict[str, Any]) -> Any:
            result = on_open(
                str(params["conn_id"]),
                str(params.get("path", "")),
                dict(params.get("query") or {}),
            )
            if asyncio.iscoroutine(result):
                result = await result
            return {"ok": result is True}

        async def message(params: dict[str, Any]) -> Any:
            frame: str | bytes = (
                params["text"]
                if params.get("text") is not None
                else base64.b64decode(params.get("data") or "")
            )
            result = on_message(str(params["conn_id"]), frame)
            if asyncio.iscoroutine(result):
                await result
            return {"ok": True}

        async def closed(params: dict[str, Any]) -> Any:
            if on_closed is not None:
                result = on_closed(str(params["conn_id"]))
                if asyncio.iscoroutine(result):
                    await result
            return {"ok": True}

        self._ctx.handle("web.ws.open", opened)
        self._ctx.handle("web.ws.message", message)
        self._ctx.handle("web.ws.closed", closed)

    async def ws_send(self, conn_id: str, frame: str | bytes) -> bool:
        """Send a text (``str``) or binary (``bytes``) frame. ``False`` if the peer left."""
        if isinstance(frame, str):
            answer = await self._ctx.call("web.ws.send", conn_id=conn_id, text=frame)
        else:
            answer = await self._ctx.call(
                "web.ws.send",
                conn_id=conn_id,
                data=base64.b64encode(frame).decode("ascii"),
            )
        return bool(answer.get("ok"))

    async def ws_close(self, conn_id: str, code: int = 1000) -> None:
        await self._ctx.call("web.ws.close", conn_id=conn_id, code=code)


class Context:
    """What an extension gets: its identity and the API namespaces."""

    def __init__(
        self,
        peer: RpcPeer,
        *,
        extension_id: str,
        data_dir: Path,
        core_api_version: str = "",
        granted: frozenset[str] = frozenset(),
    ) -> None:
        self._peer = peer
        self.extension_id = extension_id
        self.data_dir = data_dir
        self.core_api_version = core_api_version
        self.granted = granted
        self.stopping = asyncio.Event()
        self._subscriptions: dict[str, list[EventCallback]] = {}
        self._background: set[asyncio.Task[None]] = set()
        try:
            self._loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None
        self.log = Log(self)
        self.config = Config(self)
        self.storage = Storage(self)
        self.stats = Stats(self)
        self.extensions = Extensions(self)
        self.events = Events(self)
        self.interfaces = Interfaces(self)
        self.panels = Panels(self)
        self.commands = Commands(self)
        self.calls = Calls(self)
        self.live = Live(self)
        self.avatar = Avatar(self)
        self.core = CoreInfo(self)
        self.actions = Actions(self)
        self.timezone = Timezone(self)
        self.legacy = Legacy(self)
        self.chats = Chats(self)
        self.web = Web(self)
        self.endpoints = Endpoints(self)
        self.turns = Turns(self)
        self.voice = Voice(self)
        self.recon = Recon(self)
        self.prompt = Prompt(self)
        self.debrief = Debrief(self)
        self.model = Model(self)
        self.protocols = Protocols(self)
        self.vessels = Vessels(self)
        self.goals = Goals(self)
        self.bases = Bases(self)
        self.quests = Quests(self)
        self.karada = Karada(self)
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any] | Any]] = {}

    def runtime(self, name: str) -> Path | None:
        """The folder of a framework you declared in ``[[requires.runtimes]]`` (the Core fetched
        it): ``ctx.runtime("node") / "bin" / "node"``. ``None`` if you did not declare it."""
        found = os.environ.get(f"SYNTH_RUNTIME_{name.upper().replace('-', '_')}")
        return Path(found) if found else None

    def inbox_path(self, name: str = "file") -> Path:
        """A new, unique path under your data directory for a file you are about to
        send to the Core as an attachment. The directory is created for you."""
        inbox = self.data_dir / "inbox"
        inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        cleaned = "".join(c if c.isalnum() or c in "._-" else "_" for c in name).strip(
            "._"
        )
        return inbox / f"{secrets.token_hex(4)}_{cleaned or 'file'}"

    def handle(
        self, method: str, handler: Callable[[dict[str, Any]], Awaitable[Any] | Any]
    ) -> None:
        """Implement a method the Core may call on this extension."""
        self._handlers[method] = handler

    async def call(
        self, method: str, _timeout: float | None = None, **params: Any
    ) -> Any:
        """Call a Core API method. Prefer the typed namespaces."""
        try:
            return await self._peer.request(method, params or None, timeout=_timeout)
        except RpcError as exc:
            raise _raise_typed(exc) from None

    def fire(self, method: str, params: dict[str, Any]) -> None:
        """Send a notification without waiting (logs and statistics). Safe to call from a
        worker thread (``asyncio.to_thread``): it hands the send over to the extension's loop."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop = self._loop
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(self._schedule, method, params)
            return
        self._schedule(method, params)

    def _schedule(self, method: str, params: dict[str, Any]) -> None:
        task = asyncio.ensure_future(self._notify(method, params))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        try:
            await self._peer.notify(method, params)
        except RpcError:
            pass

    async def _deliver(self, topic: str, payload: Any) -> None:
        for callback in list(self._subscriptions.get(topic, ())):
            try:
                result = callback(topic, payload)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:  # noqa: BLE001 - one bad callback must not stop the rest
                self.log.error(
                    f"event callback for {topic!r} failed:\n{traceback.format_exc()}"
                )


def _load_entry(spec: str) -> Callable[[Context], Awaitable[None]]:
    module_name, _, function_name = spec.partition(":")
    module = importlib.import_module(module_name)
    function = getattr(module, function_name or "main")
    if not asyncio.iscoroutinefunction(function):
        raise TypeError(f"{spec} must be an 'async def main(ctx)'")
    return function


class _ThreadReader:
    """Line reader for a pipe that the Windows Proactor loop cannot wrap.

    ``connect_read_pipe``/``connect_write_pipe`` reject the inherited stdio
    handles on Windows (WinError 87, the parameter is incorrect), so the
    extension reads its stdin through a worker thread instead.
    """

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    async def readline(self) -> bytes:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._stream.readline)


class _ThreadWriter:
    """Writer counterpart of :class:`_ThreadReader` (flush in a worker thread)."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, data: bytes) -> None:
        self._stream.write(data)

    async def drain(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._stream.flush)

    def close(self) -> None:
        try:
            self._stream.close()
        except Exception:  # noqa: BLE001 - closing a dead pipe is not an error
            pass


async def open_streams(in_fd: int, out_fd: int) -> tuple[Any, Any]:
    """Wrap the protocol file descriptors in asyncio streams."""
    if sys.platform == "win32":
        return (
            _ThreadReader(os.fdopen(in_fd, "rb", buffering=0)),
            _ThreadWriter(os.fdopen(out_fd, "wb", buffering=0)),
        )
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=MAX_MESSAGE_BYTES + 1)
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(reader),
        os.fdopen(in_fd, "rb", buffering=0),
    )
    transport, protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, os.fdopen(out_fd, "wb", buffering=0)
    )
    writer = asyncio.StreamWriter(transport, protocol, None, loop)
    return reader, writer


async def run_extension(
    reader: asyncio.StreamReader,
    writer: Any,
    *,
    extension_id: str,
    data_dir: Path,
    entry: str,
    stop_grace: float = DEFAULT_STOP_GRACE,
) -> int:
    """Handshake with the Core, run the extension's ``main`` and return an exit code."""
    ctx: Context | None = None
    main_task: asyncio.Task[None] | None = None

    async def handler(method: str, params: Any, notification: bool) -> Any:
        if method == "lifecycle.ping":
            return {"pong": True}
        if method == "lifecycle.stop":
            assert ctx is not None
            ctx.stopping.set()
            grace = stop_grace
            if isinstance(params, dict) and isinstance(
                params.get("grace"), (int, float)
            ):
                grace = float(params["grace"])
            asyncio.ensure_future(_stop_after(grace))
            return {"stopping": True}
        if method == "events.deliver" and isinstance(params, dict) and ctx is not None:
            await ctx._deliver(str(params.get("topic")), params.get("payload"))  # noqa: SLF001
            return None
        if ctx is not None and method in ctx._handlers:  # noqa: SLF001
            result = ctx._handlers[method](params if isinstance(params, dict) else {})  # noqa: SLF001
            if asyncio.iscoroutine(result):
                result = await result
            return result
        raise RpcError(ErrorCode.METHOD_NOT_FOUND, f"unknown method: {method}")

    async def _stop_after(grace: float) -> None:
        await asyncio.sleep(grace)
        if main_task is not None and not main_task.done():
            main_task.cancel()

    def report(method: str, exc: BaseException) -> None:
        """A handler that raised: the Core only sees "internal error", so say why on stderr
        (the Core logs an extension's stderr)."""
        print(f"[{extension_id}] {method} raised:", file=sys.stderr)
        traceback.print_exception(exc, file=sys.stderr)

    peer = RpcPeer(reader, writer, handler, name=f"ext:{extension_id}", on_error=report)
    serve = asyncio.ensure_future(peer.serve())
    exit_code = 0
    try:
        hello = await peer.request(
            "session.hello",
            {
                "protocol": PROTOCOL_VERSION,
                "sdk_version": __version__,
                "extension_id": extension_id,
            },
            timeout=10,
        )
        ctx = Context(
            peer,
            extension_id=extension_id,
            data_dir=data_dir,
            core_api_version=str(hello.get("core_api_version", "")),
            granted=frozenset(hello.get("granted", ())),
        )
        entry_main = _load_entry(entry)
        main_task = asyncio.ensure_future(entry_main(ctx))
        done, _ = await asyncio.wait(
            {main_task, asyncio.ensure_future(peer.wait_closed())},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if main_task in done:
            try:
                main_task.result()
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                ctx.log.error(f"extension crashed:\n{traceback.format_exc()}")
                await asyncio.sleep(0.05)  # let the log line out
                exit_code = 1
        else:
            main_task.cancel()  # the Core went away
            exit_code = 0
        if exit_code == 0 and not peer.closed:
            await peer.notify("session.bye")
    except RpcError:
        exit_code = 2
    except Exception:  # noqa: BLE001
        exit_code = 1
    finally:
        await peer.close()
        serve.cancel()
        await asyncio.gather(serve, return_exceptions=True)
    return exit_code
