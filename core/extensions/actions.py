"""Actions an extension gives the model (capability ``actions.provide``).

An interface can already offer actions of its own, next to ``send_message``. Most plugins that
are not interfaces (the weather, a document reader, a home-automation bridge, a PDF voice) are
only that: a few things the model may *do*. This is their API.

``actions.provide``
    the extension describes its actions, once it is ready (and again whenever they change; the
    new list replaces the old one). Every name must be one the manifest lists in
    ``provides.actions``. The Core registers a plugin that stands for the extension: the actions
    reach the prompt like any other, the Core validates a payload against the declared fields, and
    the Core's safety policy applies (``security_level``, ``external_effects``).

``action.execute`` (Core to extension)
    called when the model uses one of the actions: ``{"name", "payload", "turn"}`` (``turn`` is
    ``{"beat": bool, "beat_type": str}``, from the turn's routing metadata: whether the synth is on
    one of its own beats, so an action that changes the world can refuse); the extension answers
    ``{"status", "message", "data", "files"}``. ``data`` (an object, JSON, at most 64,000 bytes) is
    handed to the model as it is, next to ``message``. The call has a time limit. ``files`` (at most 4, each
    ``{"path", "filename", "mime_type"}``, paths inside the extension's own data directory, such as
    a picture it made) are copied by the Core into its own media tree, checked like any inbound
    attachment, and the answer the model reads carries the Core's paths, which it can attach to a
    message with ``send_message``. The extension's own copies are removed.

``actions.inject``
    the extension gives the model a block of text in the prompt (the weather, what the
    house is doing): ``{"blocks": {name: {"heading": "Weather", "text": "...", "when":
    "always" | "chat" | "beat", "supersedes": "weather" | "location"}}}``, at most 8,
    each up to 4,000 characters. The list replaces the previous one; an empty ``blocks`` removes
    them all. ``when`` says on which turns it rides: every turn (default), only the ones a person
    starts (``chat``) or only the ones the synth starts itself (``beat``); the Core decides from
    the turn's routing metadata, never from its text; ``beat_types`` (a list of names or
    ``*`` patterns) narrows a ``beat`` block to those kinds of beat. ``supersedes`` names a built-in provider
    whose own text for the same thing is dropped while this block is present. The Core keeps the
    latest and renders it under ``[Heading]``; the extension pushes when its data changes, so a
    prompt never waits for it.

The plugin is removed when the extension stops. Nothing here persists: an extension starting or
stopping is not the operator switching a plugin off.

Spec of one action::

    {"description": "What it does, for the model.",
     "fields": {"city": {"type": "string", "description": "...", "optional": true,
                         "example": "Rome"}},
     "notes": ["Only when the person asks."],
     "security_level": "low" | "medium" | "high",        # default "medium"
     "external_effects": ["network"],                    # optional
     "repeatable": true}                                 # a poll the agent may call again

A field's ``type`` is ``string``, ``integer``, ``number``, ``boolean``, ``object``, ``array`` or
``any`` or ``file``. A ``file`` field takes a path the model names (a PDF to read, a picture to
edit): the Core checks it with the same sandbox rule as a file the model attaches to a message
(allowed roots, no credential files), copies it into the extension's own data directory, hands the
extension that copy as the field's value and removes it when ``action.execute`` returns. A path the
sandbox refuses fails the action before the extension is called.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core import context_blocks
from core.extensions.gateway import (
    ApiMethod,
    CallContext,
    Gateway,
    Param,
    Session,
    extension_slug,
)

CAP_ACTIONS = "actions.provide"

MAX_ACTIONS = 20
MAX_FIELDS = 8
MAX_NOTES = 5
MAX_BLOCKS = 8
MAX_BLOCK_TEXT = 4000
MAX_RESULT_FILES = 4
WHEN = ("always", "chat", "beat")
MAX_TEXT = 400
EXECUTE_TIMEOUT = 60.0
LEVELS = ("low", "medium", "high")
FIELD_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
    "any": object,
    #: A path the model names to a file the extension needs (``file`` inputs, below).
    "file": str,
}
MAX_DATA_BYTES = 64_000

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,59}$")


class ActionHost(Protocol):
    """What the Core offers: a place to register a plugin and take it away."""

    async def register(self, name: str, plugin: Any) -> None: ...

    async def unregister(self, name: str, plugin: Any) -> None: ...


def _text(value: Any, what: str, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        raise RpcError(ErrorCode.INVALID_PARAMS, f"{what} must be a string")
    return value[:limit]


def clean_specs(
    raw: Mapping[str, Any], declared: tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    """The validated, normalised actions. Raises ``RpcError`` for anything off."""
    if not raw or len(raw) > MAX_ACTIONS:
        raise RpcError(ErrorCode.INVALID_PARAMS, f"between 1 and {MAX_ACTIONS} actions")
    specs: dict[str, dict[str, Any]] = {}
    for name, spec in raw.items():
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise RpcError(ErrorCode.INVALID_PARAMS, f"{name!r} is not an action name")
        if name not in declared:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"{name} is not in the manifest's provides.actions",
            )
        if not isinstance(spec, Mapping):
            raise RpcError(ErrorCode.INVALID_PARAMS, f"{name}: a spec is an object")
        fields_in = spec.get("fields") or {}
        if not isinstance(fields_in, Mapping) or len(fields_in) > MAX_FIELDS:
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"{name}: at most {MAX_FIELDS} fields"
            )
        fields: dict[str, dict[str, Any]] = {}
        for field_name, field in fields_in.items():
            if not isinstance(field_name, str) or not _NAME_RE.match(field_name):
                raise RpcError(
                    ErrorCode.INVALID_PARAMS,
                    f"{name}: {field_name!r} is not a field name",
                )
            if not isinstance(field, Mapping):
                raise RpcError(
                    ErrorCode.INVALID_PARAMS, f"{name}.{field_name}: an object"
                )
            kind = str(field.get("type", "string"))
            if kind not in FIELD_TYPES:
                raise RpcError(
                    ErrorCode.INVALID_PARAMS,
                    f"{name}.{field_name}: type is one of {', '.join(FIELD_TYPES)}",
                )
            entry: dict[str, Any] = {"type": kind}
            if field.get("optional"):
                entry["optional"] = True
            if field.get("description") is not None:
                entry["description"] = _text(
                    field["description"], f"{name}.{field_name}"
                )
            if field.get("example") is not None:
                entry["example"] = _text(
                    str(field["example"]), f"{name}.{field_name}", 120
                )
            fields[field_name] = entry
        notes_in = spec.get("notes") or []
        if not isinstance(notes_in, list) or len(notes_in) > MAX_NOTES:
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"{name}: at most {MAX_NOTES} notes"
            )
        level = str(spec.get("security_level", "medium"))
        if level not in LEVELS:
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"{name}: security_level is one of {LEVELS}"
            )
        effects = spec.get("external_effects") or []
        if not isinstance(effects, list) or not all(
            isinstance(e, str) for e in effects
        ):
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"{name}: external_effects is a list of text"
            )
        specs[name] = {
            "repeatable": bool(spec.get("repeatable")),
            "description": _text(spec.get("description", ""), f"{name}.description"),
            "fields": fields,
            "notes": [_text(n, f"{name}.notes") for n in notes_in],
            "security_level": level,
            "external_effects": [e[:40] for e in effects[:5]],
        }
    return specs


@dataclass(frozen=True)
class Block:
    heading: str
    text: str
    when: str = "always"
    supersedes: str | None = None
    beat_types: tuple[str, ...] = ()


def beat_info(message: Any, context_memory: Any) -> tuple[bool, str]:
    """``(is_beat, beat_type)``: whether the turn is one the synth started itself (a GRILLO
    beat), from the routing markers the chain puts on it, never from the message text."""
    is_beat, beat_type = False, ""
    if isinstance(context_memory, Mapping):
        is_beat = bool(context_memory.get("grillo_beat"))
        beat_type = str(context_memory.get("beat_type") or "")
    if not is_beat:
        is_beat = bool(getattr(message, "grillo_beat", False))
        beat_type = beat_type or str(getattr(message, "beat_type", "") or "")
    return is_beat, beat_type


def _beat_matches(beat_type: str, patterns: tuple[str, ...]) -> bool:
    """Whether ``beat_type`` is one of ``patterns`` (``fnmatch`` wildcards, case-insensitive);
    no patterns means every beat."""
    if not patterns:
        return True
    name = beat_type.strip().lower()
    return any(fnmatch.fnmatchcase(name, p.strip().lower()) for p in patterns)


def is_beat_turn(message: Any, context_memory: Any) -> bool:
    return beat_info(message, context_memory)[0]


def clean_blocks(raw: Mapping[str, Any]) -> dict[str, Block]:
    """The validated blocks."""
    if len(raw) > MAX_BLOCKS:
        raise RpcError(ErrorCode.INVALID_PARAMS, f"at most {MAX_BLOCKS} blocks")
    blocks: dict[str, Block] = {}
    for name, block in raw.items():
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise RpcError(ErrorCode.INVALID_PARAMS, f"{name!r} is not a block name")
        if not isinstance(block, Mapping):
            raise RpcError(ErrorCode.INVALID_PARAMS, f"{name}: a block is an object")
        heading = context_blocks.clean_heading(str(block.get("heading", "")))
        if heading is None:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"{name}: heading is 1 to 40 characters, no brackets or line breaks",
            )
        text = block.get("text", "")
        if not isinstance(text, str):
            raise RpcError(ErrorCode.INVALID_PARAMS, f"{name}: text must be a string")
        when = str(block.get("when", "always"))
        if when not in WHEN:
            raise RpcError(ErrorCode.INVALID_PARAMS, f"{name}: when is one of {WHEN}")
        supersedes = block.get("supersedes")
        if supersedes is not None and supersedes not in context_blocks.SUPERSEDABLE:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"{name}: supersedes is one of {context_blocks.SUPERSEDABLE}",
            )
        types = block.get("beat_types") or []
        if (
            not isinstance(types, list)
            or len(types) > 20
            or not all(isinstance(t, str) and 0 < len(t) <= 60 for t in types)
        ):
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"{name}: beat_types is a short list of text"
            )
        blocks[name] = Block(
            heading, text[:MAX_BLOCK_TEXT], when, supersedes, tuple(types)
        )
    return blocks


def _prompt_field(field: Mapping[str, Any]) -> dict[str, Any]:
    """A field as the prompt shows it: a ``file`` is a path, said so."""
    shown = {
        key: value
        for key, value in field.items()
        if key in ("type", "example", "description", "optional")
    }
    if shown.get("type") == "file":
        shown["type"] = "string"
        shown["description"] = (
            str(shown.get("description", "")) + " (path of a file)"
        ).strip()
    return shown


def _json_schema(fields: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The JSON schema of an action's fields, as the Core's registry and the engines read it."""
    properties: dict[str, Any] = {}
    for name, field in fields.items():
        shown = _prompt_field(field)
        entry: dict[str, Any] = {}
        kind = shown.get("type")
        if kind and kind != "any":
            entry["type"] = kind
        if shown.get("description"):
            entry["description"] = shown["description"]
        properties[name] = entry
    return {
        "type": "object",
        "properties": properties,
        "required": [n for n, f in fields.items() if not f.get("optional")],
    }


class RemoteActionPlugin:
    """A plugin that stands for an extension's actions in the Core's registry."""

    def __init__(
        self,
        session: Session,
        specs: dict[str, dict[str, Any]],
        display_name: str,
        description: str = "",
        media: Callable[[], Any] | None = None,
    ) -> None:
        self._session = session
        self._media = media or (lambda: None)
        self.specs = specs
        self.display_name = display_name
        self.description = description
        self.extension_id = session.extension_id
        #: ``name -> ([Heading], text)``: what goes in every prompt (``actions.inject``).
        self.blocks: dict[str, Block] = {}
        self.name = plugin_name(session.extension_id)

    def block_key(self, name: str) -> str:
        return f"ext_{self.name}_{name}"

    # ------------------------------------------------------- declaration

    def get_metadata(self) -> dict[str, Any]:
        return {
            "display_name": self.display_name,
            "description": self.description,
            "category": "Various",
            "extension_id": self.extension_id,
        }

    def get_supported_actions(self) -> dict[str, Any]:
        supported: dict[str, Any] = {
            name: {
                "description": spec["description"],
                # The schema as declared, with each field's type and description. A bare list
                # of field names made the converter type every field ``string``, so an
                # engine that follows the manifest sent ``"4000"`` for an integer and the
                # call was refused.
                "schema": _json_schema(spec["fields"]),
                "brief": spec["description"],
                "required_fields": [
                    f for f, d in spec["fields"].items() if not d.get("optional")
                ],
                "optional_fields": [
                    f for f, d in spec["fields"].items() if d.get("optional")
                ],
                "security_level": spec["security_level"],
                "external_effects": list(spec["external_effects"]),
                **({"repeatable": True} if spec.get("repeatable") else {}),
            }
            for name, spec in self.specs.items()
        }
        if self.blocks:
            # How the Core's prompt builder finds the plugins that add a block of text.
            supported["static_inject"] = {
                "description": f"{self.display_name}: context for every prompt",
                "required_fields": [],
                "optional_fields": [],
            }
        return supported

    async def get_static_injection(
        self, message: Any = None, context_memory: Any = None
    ) -> dict[str, str]:
        beat, beat_type = beat_info(message, context_memory)
        return {
            self.block_key(name): block.text
            for name, block in self.blocks.items()
            if block.text
            and block.when in ("always", "beat" if beat else "chat")
            and (not beat or _beat_matches(beat_type, block.beat_types))
        }

    def get_prompt_instructions(self, action_name: str) -> dict[str, Any]:
        spec = self.specs.get(action_name)
        if spec is None:
            return {}
        return {
            "description": spec["description"],
            "payload": {
                name: _prompt_field(field) for name, field in spec["fields"].items()
            },
            "important_notes": list(spec["notes"]),
        }

    def validate_payload(self, action_type: str, payload: dict[str, Any]) -> list[str]:
        spec = self.specs.get(action_type)
        if spec is None:
            return []
        problems: list[str] = []
        for name, field in spec["fields"].items():
            value = payload.get(name)
            if value is None:
                if not field.get("optional"):
                    problems.append(f"payload.{name} is required")
                continue
            kind = FIELD_TYPES[field["type"]]
            if field["type"] == "any":
                continue
            if not isinstance(value, kind) or (
                field["type"] not in ("boolean",) and isinstance(value, bool)
            ):
                problems.append(f"payload.{name} must be a {field['type']}")
        return problems

    # --------------------------------------------------------- execution

    async def execute_action(
        self,
        action: dict[str, Any],
        context: Any = None,
        bot: Any = None,
        original_message: Any = None,
    ) -> dict[str, Any]:
        name = action.get("type") or action.get("action")
        if name not in self.specs:
            return {"status": "failed", "message": f"Unknown action {name}"}
        raw = action.get("payload")
        payload = dict(raw) if isinstance(raw, Mapping) else {}
        from core.extensions.turn_info import session_reads_text, turn_snapshot

        turn = turn_snapshot(
            original_message,
            context,
            include_text=session_reads_text(self._session),
        )
        staged: list[Any] = []
        try:
            refusal = await self._stage_files(name, payload, staged)
            if refusal:
                return {"status": "failed", "message": refusal}
            try:
                result = await self._session.call(
                    "action.execute",
                    {"name": name, "payload": payload, "turn": turn},
                    timeout=EXECUTE_TIMEOUT,
                )
            except RpcError as exc:
                return {"status": "failed", "message": exc.message[:200]}
        finally:
            for item in staged:
                await asyncio.to_thread(item.cleanup)
        if not isinstance(result, Mapping):
            return {"status": "failed", "message": "no result"}
        answer: dict[str, Any] = {
            "status": str(result.get("status", "failed"))[:20],
            "message": str(result.get("message", ""))[:2000],
        }
        data = result.get("data")
        if isinstance(data, Mapping):
            try:
                text = json.dumps(data, default=str)
            except (TypeError, ValueError):
                text = ""
            if text and len(text) <= MAX_DATA_BYTES:
                answer["data"] = json.loads(text)
        files = await self._import_files(result.get("files"))
        if files:
            answer["files"] = files
            answer["note"] = (
                "attach these paths to a message with send_message to share the files"
            )
        elif result.get("files"):
            answer["status"] = "failed"
            answer["message"] = (
                answer["message"] + " (its files could not be taken)"
            ).strip()
        return answer

    async def _stage_files(
        self, name: str, payload: dict[str, Any], staged: list[Any]
    ) -> str:
        """Replace each ``file`` field of ``payload`` by the extension's own copy. Returns why
        it could not (the sandbox refused the path, no media bridge), or ``""``."""
        for field, spec in self.specs[name]["fields"].items():
            value = payload.get(field)
            if spec["type"] != "file" or not value:
                continue
            media = self._media()
            if media is None:
                return f"{field}: files cannot be passed to the extension now"
            try:
                got = await media.stage_input(self.extension_id, [str(value)])
            except Exception:  # noqa: BLE001 - a full disk or a gone directory
                return f"{field}: the file could not be copied for the extension"
            staged.append(got)
            if not got.items:
                reason = got.rejected[0][1] if got.rejected else "refused"
                return f"{field}: {reason}"
            payload[field] = got.items[0]["path"]
        return ""

    async def _import_files(self, raw: Any) -> list[dict[str, Any]]:
        """The Core's own copies of the files the extension made, or ``[]``."""
        media = self._media()
        if media is None or not isinstance(raw, list) or not raw:
            return []
        items = [
            {
                "path": str(item.get("path", "")),
                "filename": str(item.get("filename", ""))[:120],
                "mime_type": str(item.get("mime_type", ""))[:100],
            }
            for item in raw[:MAX_RESULT_FILES]
            if isinstance(item, Mapping)
        ]
        try:
            copies = await media.import_inbound(self.extension_id, items)
        except Exception:  # noqa: BLE001 - a bad path or a full quota is a failed attach
            return []
        return [
            {
                "path": str(c["path"]),
                "mime_type": str(c.get("mime_type", "")),
                "filename": str(c.get("filename", "")),
            }
            for c in copies
        ]


def plugin_name(extension_id: str) -> str:
    """The name the plugin is registered under: ``publisher_name``."""
    return extension_slug(extension_id).replace(".", "_")


def register_action_api(
    gateway: Gateway,
    host: ActionHost,
    media: Callable[[], Any] | None = None,
) -> None:
    """Register ``actions.provide`` and ``actions.inject``, and take the plugin away when the
    extension goes."""

    def current(session: Session) -> dict[str, Any]:
        return session.state.setdefault("actions", {"plugin": None})

    def forget_blocks(plugin: RemoteActionPlugin) -> None:
        for name in plugin.blocks:
            context_blocks.unregister(plugin.block_key(name))

    def on_attach(session: Session) -> None:
        async def cleanup() -> None:
            slot = current(session)
            plugin = slot["plugin"]
            if plugin is not None:
                slot["plugin"] = None
                forget_blocks(plugin)
                await host.unregister(plugin.name, plugin)

        session.on_close(cleanup)

    gateway.on_attach.append(on_attach)

    async def replace(
        ctx: CallContext,
        specs: dict[str, dict[str, Any]],
        blocks: dict[str, Block],
        display: str,
    ) -> RemoteActionPlugin:
        """Register a new plugin in place of the old one (the registry reads a plugin's
        actions when it is registered, so a change of actions is a new registration)."""
        slot = current(ctx.session)
        plugin = RemoteActionPlugin(
            ctx.session, specs, display, str(ctx.manifest.description or ""), media
        )
        plugin.blocks = blocks
        old = slot["plugin"]
        if old is not None:
            await host.unregister(old.name, old)
        await host.register(plugin.name, plugin)
        slot["plugin"] = plugin
        return plugin

    def display_of(ctx: CallContext, given: str = "") -> str:
        return given or ctx.manifest.name or ctx.extension_id

    async def provide(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        raw_actions = args["actions"]
        specs = (
            {}
            if isinstance(raw_actions, Mapping) and not raw_actions
            else clean_specs(raw_actions, ctx.manifest.provides.actions)
        )
        old = current(ctx.session)["plugin"]
        blocks = dict(old.blocks) if old is not None else {}
        if not specs and not blocks:
            # An empty set withdraws the actions (a setting can switch them off
            # at run time; the extension does not have to reconnect).
            if old is not None:
                current(ctx.session)["plugin"] = None
                forget_blocks(old)
                await host.unregister(old.name, old)
            return {"registered": []}
        await replace(ctx, specs, blocks, display_of(ctx, args["display_name"]))
        return {"registered": sorted(specs)}

    async def inject(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        blocks = clean_blocks(args["blocks"])
        old = current(ctx.session)["plugin"]
        if old is None:
            plugin = await replace(ctx, {}, blocks, display_of(ctx))
        else:
            had = bool(old.blocks)
            forget_blocks(old)
            old.blocks = blocks
            plugin = old
            if had != bool(blocks):  # whether it offers ``static_inject`` changed
                plugin = await replace(ctx, old.specs, blocks, old.display_name)
        for name, block in blocks.items():
            context_blocks.register(
                plugin.block_key(name), block.heading, block.supersedes
            )
        return {"blocks": sorted(blocks)}

    gateway.register(
        ApiMethod(
            "actions.provide",
            CAP_ACTIONS,
            (
                Param("actions", "object"),
                Param(
                    "display_name",
                    required=False,
                    default="",
                    max_length=60,
                    pattern=re.compile(r"[^\x00-\x1f]*"),
                ),
            ),
            provide,
            "Give the model actions: the extension's declared ones, with their fields.",
        )
    )
    gateway.register(
        ApiMethod(
            "actions.inject",
            CAP_ACTIONS,
            (Param("blocks", "object"),),
            inject,
            "Put blocks of text in every prompt (replaces the previous ones).",
        )
    )
