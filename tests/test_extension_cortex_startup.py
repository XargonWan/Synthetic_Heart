import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from core import message_queue as queue
from core import cortex_startup as boot


@pytest.mark.asyncio
async def test_boot_waits_for_async_registration_and_loads_once(monkeypatch):
    ready = []
    ep = SimpleNamespace(
        engine_name=lambda: "chosen",
        protocol=SimpleNamespace(value="vendor"),
        effective_subsystem_map=lambda: {"cortex": True},
    )
    monkeypatch.setattr(
        "core.external_endpoints.registry.get_external_endpoint_registry",
        lambda: SimpleNamespace(list_endpoints=AsyncMock(return_value=[ep])),
    )
    monkeypatch.setattr(
        "core.cortex_registry.get_cortex_registry",
        lambda: SimpleNamespace(get_available_engines=lambda: ready),
    )
    monkeypatch.setattr(
        queue.plugin_instance, "get_plugin", lambda: state.get("plugin")
    )
    state = {}

    async def load():
        assert ready == ["chosen"]
        state["plugin"] = object()

    callback = AsyncMock(side_effect=load)
    boot.begin()
    assert await boot.defer("chosen")
    waits = [
        asyncio.create_task(queue.ensure_active_plugin(reason))
        for reason in ("incoming message", "queued message")
    ]
    await asyncio.sleep(0)
    assert not any(t.done() for t in waits)
    asyncio.get_running_loop().call_soon(ready.append, "chosen")
    await boot.finish(callback)
    assert await asyncio.gather(*waits) == [state["plugin"]] * 2
    callback.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_extension_releases_waiters(monkeypatch):
    monkeypatch.setattr(boot, "_pending", "absent")
    monkeypatch.setattr(boot, "_registered", lambda name: False)
    monkeypatch.setattr(boot, "_RESYNC_SECONDS", 0.01)
    monkeypatch.setattr(boot, "_gate", asyncio.Event())
    waiting = asyncio.create_task(boot.wait())
    await asyncio.sleep(0)
    failed = AsyncMock(side_effect=ValueError("unavailable"))
    with pytest.raises(ValueError):
        await boot.finish(failed)
    await asyncio.wait_for(waiting, 0.2)
    assert boot._gate is None


@pytest.mark.asyncio
async def test_no_gate_for_registered_engine(monkeypatch):
    monkeypatch.setattr(boot, "_registered", lambda name: True)
    boot.begin()
    assert not await boot.defer("builtin")
    await asyncio.wait_for(boot.wait(), 0.1)
    load = AsyncMock()
    await boot.finish(load)
    load.assert_not_called()
