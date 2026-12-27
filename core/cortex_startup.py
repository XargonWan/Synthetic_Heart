"""One startup barrier for an engine provided by a late-starting extension."""

import asyncio
from collections.abc import Awaitable, Callable

_gate: asyncio.Event | None = None
_pending: str | None = None
_starting = False
_RESYNC_SECONDS = 5.0


def begin() -> None:
    global _starting
    _starting = True


def _registered(name: str) -> bool:
    from core.cortex_registry import get_cortex_registry

    return name in get_cortex_registry().get_available_engines()


async def defer(name: str) -> bool:
    global _gate, _pending
    if not _starting or _registered(name):
        return False
    from core.extensions.protocols import CoreProtocolHost
    from core.external_endpoints.registry import get_external_endpoint_registry

    endpoints = await get_external_endpoint_registry().list_endpoints(enabled_only=True)
    if not any(
        ep.engine_name() == name
        and ep.protocol.value not in CoreProtocolHost.BUILTIN
        and ep.effective_subsystem_map().get("cortex")
        for ep in endpoints
    ):
        return False
    _pending = name
    _gate = asyncio.Event()
    return True


async def wait() -> None:
    gate = _gate
    if gate is not None:
        try:
            await asyncio.wait_for(gate.wait(), timeout=90)
        except asyncio.TimeoutError:
            # Fall through to the normal on-demand load if extension startup hangs.
            pass


async def finish(load: Callable[[], Awaitable[None]]) -> None:
    global _starting, _gate, _pending
    _starting = False
    try:
        if _pending:
            # Protocol registration schedules endpoint resync as a separate task.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + _RESYNC_SECONDS
            while not _registered(_pending) and loop.time() < deadline:
                await asyncio.sleep(0.05)
            await load()
    finally:
        if _gate is not None:
            _gate.set()
        _gate = None
        _pending = None
