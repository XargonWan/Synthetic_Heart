"""External endpoints an extension provides (capability ``endpoints.manage``).

An LLM, speech or vision service an extension fronts shows up in the Engines page as an
*external endpoint*: a name, a base URL and some settings. The extension does not run the
engine inside the Core; it only makes sure the endpoint exists and keeps its settings
current.

What it may touch is narrow, because an endpoint can hold an API key and a URL decides
where that key is sent:

* only endpoints whose **names the manifest declares** (``provides.endpoints``);
* never one that **holds an API key**: the extension cannot read, set or keep a key, and
  cannot repoint a keyed endpoint;
* an existing endpoint only gets settings it **lacks** (``extra_config`` keys the operator
  set are left alone) or, with a call of its own, a new base URL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlparse

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param
from synth_sdk.rpc import ErrorCode, RpcError

CAP_ENDPOINTS = "endpoints.manage"
#: Subsystems an endpoint can be mapped to.
SUBSYSTEMS = frozenset({"cortex", "vox", "auris", "live", "vision"})
MAX_EXTRA_BYTES = 4096
PROTOCOLS = ("openai",)
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,62}$")


@dataclass
class EndpointInfo:
    id: int
    name: str
    base_url: str
    has_key: bool
    extra_config: dict[str, Any] = field(default_factory=dict)


class EndpointPort(Protocol):
    async def get(self, name: str) -> EndpointInfo | None: ...

    async def count_cortex(self) -> int:
        """How many enabled endpoints serve the cortex (an LLM): what "the operator has a
        model configured" means. Voice and hearing engines do not count."""
        ...

    async def add(
        self,
        name: str,
        display_label: str,
        base_url: str,
        protocol: str,
        extra_config: dict[str, Any],
        subsystem_map: dict[str, bool],
    ) -> int: ...

    async def update(
        self,
        endpoint_id: int,
        *,
        base_url: str | None = None,
        extra_config: dict[str, Any] | None = None,
    ) -> None: ...


def _declared(ctx: CallContext, name: str) -> None:
    if name not in ctx.manifest.provides.endpoints:
        raise RpcError(
            ErrorCode.PERMISSION_DENIED,
            f"endpoint {name!r} is not declared in the manifest (provides.endpoints)",
        )


def _url(value: str) -> str:
    if value == "":  # a local engine (a protocol that needs no address)
        return value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RpcError(ErrorCode.INVALID_PARAMS, "base_url must be an http(s) URL")
    if parsed.username or parsed.password:
        raise RpcError(ErrorCode.INVALID_PARAMS, "base_url must not carry credentials")
    return value


def _extra(raw: dict[str, Any]) -> dict[str, Any]:
    import json

    if len(json.dumps(raw)) > MAX_EXTRA_BYTES:
        raise RpcError(ErrorCode.INVALID_PARAMS, "extra_config is too large")
    for key in raw:
        if not isinstance(key, str) or not 0 < len(key) <= 64 or key.startswith("_"):
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"extra_config key {key!r} is not allowed"
            )
    return raw


def _subsystems(raw: dict[str, Any]) -> dict[str, bool]:
    unknown = sorted(set(raw) - SUBSYSTEMS)
    if unknown or not all(isinstance(v, bool) for v in raw.values()):
        raise RpcError(
            ErrorCode.INVALID_PARAMS,
            f"subsystem_map takes booleans for {', '.join(sorted(SUBSYSTEMS))}",
        )
    return dict(raw)


def _protocol(ctx: CallContext, protocol: str) -> str:
    own = {p.name for p in ctx.manifest.provides.protocols}
    if protocol not in PROTOCOLS and protocol not in own:
        raise RpcError(
            ErrorCode.INVALID_PARAMS,
            f"protocol {protocol!r} is neither {', '.join(PROTOCOLS)} nor one this "
            "extension provides (provides.protocols)",
        )
    return protocol


def _not_keyed(found: EndpointInfo) -> None:
    if found.has_key:
        raise RpcError(
            ErrorCode.PERMISSION_DENIED,
            f"endpoint {found.name!r} holds an API key: it is the operator's, not yours",
        )


def register_endpoint_api(gateway: Gateway, port: EndpointPort) -> None:
    """Register the ``endpoints.*`` calls on the gateway.

    One call, one operation: ``get`` and ``has_cortex`` read, ``add`` creates,
    ``fill`` adds the settings an endpoint lacks, ``repoint`` changes its address. An
    extension that wants "create it, or complete it" asks ``get`` first and picks the
    call; what to do when the operator already has a model is its own decision, taken
    from ``has_cortex``."""

    async def existing(ctx: CallContext, name: str) -> EndpointInfo:
        _declared(ctx, name)
        found = await port.get(name)
        if found is None:
            raise RpcError(
                ErrorCode.INVALID_PARAMS, f"endpoint {name!r} does not exist"
            )
        _not_keyed(found)
        return found

    async def get(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        _declared(ctx, args["name"])
        found = await port.get(args["name"])
        if found is None:
            return {"exists": False}
        return {
            "exists": True,
            "id": found.id,
            "base_url": found.base_url,
            "has_key": found.has_key,
        }

    async def has_cortex(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        return {"has_cortex": await port.count_cortex() > 0}

    async def add(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        name = args["name"]
        _declared(ctx, name)
        protocol = _protocol(ctx, args["protocol"])
        base_url = _url(args["base_url"])
        extra = _extra(args["extra_config"])
        subsystems = _subsystems(args["subsystem_map"])
        if await port.get(name) is not None:
            raise RpcError(
                ErrorCode.INVALID_PARAMS,
                f"endpoint {name!r} already exists: use endpoints.fill or "
                "endpoints.repoint",
            )
        created = await port.add(
            name, args["display_label"] or name, base_url, protocol, extra, subsystems
        )
        return {"id": created}

    async def fill(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        found = await existing(ctx, args["name"])
        extra = _extra(args["extra_config"])
        missing = {k: v for k, v in extra.items() if k not in found.extra_config}
        if missing:
            await port.update(found.id, extra_config={**found.extra_config, **missing})
        return {"added": sorted(missing)}

    async def repoint(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        found = await existing(ctx, args["name"])
        base_url = _url(args["base_url"])
        if base_url == found.base_url:
            return {"changed": False}
        await port.update(found.id, base_url=base_url)
        return {"changed": True}

    name_param = Param("name", "str", max_length=63, pattern=NAME_RE)
    gateway.register(
        ApiMethod(
            "endpoints.get",
            CAP_ENDPOINTS,
            (name_param,),
            get,
            "Whether a declared endpoint exists, and its base URL.",
        )
    )
    gateway.register(
        ApiMethod(
            "endpoints.has_cortex",
            CAP_ENDPOINTS,
            (),
            has_cortex,
            "Whether the operator has an enabled endpoint that serves the cortex.",
        )
    )
    gateway.register(
        ApiMethod(
            "endpoints.add",
            CAP_ENDPOINTS,
            (
                name_param,
                Param("base_url", "str", max_length=512),
                Param(
                    "display_label", "str", required=False, default="", max_length=120
                ),
                Param(
                    "protocol",
                    "str",
                    required=False,
                    default="openai",
                    max_length=32,
                ),
                Param("extra_config", "object", required=False, default={}),
                Param("subsystem_map", "object", required=False, default={}),
            ),
            add,
            "Create a declared endpoint that does not exist yet.",
        )
    )
    gateway.register(
        ApiMethod(
            "endpoints.fill",
            CAP_ENDPOINTS,
            (name_param, Param("extra_config", "object")),
            fill,
            "Add the settings a declared endpoint lacks; the ones it has stay as they are.",
        )
    )
    gateway.register(
        ApiMethod(
            "endpoints.repoint",
            CAP_ENDPOINTS,
            (name_param, Param("base_url", "str", max_length=512)),
            repoint,
            "Change the base URL of a declared endpoint (to heal a known-stale address).",
        )
    )
