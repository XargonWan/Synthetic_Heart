"""A cached endpoint proxy must stop sharing data when its grant is revoked."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.manifest import ProtocolProvision
from core.extensions.protocols import CAP_PROTOCOL, adapter_class


@pytest.mark.asyncio
async def test_cached_adapter_checks_consent_before_rpc_and_staging() -> None:
    grants = {CAP_PROTOCOL}
    session = SimpleNamespace(
        allowed=grants.__contains__, call=AsyncMock(return_value=True)
    )
    media = SimpleNamespace(stage_core_files=AsyncMock())
    adapter = adapter_class()(
        session,
        ProtocolProvision("example", "", ("health", "chat", "vision")),
        SimpleNamespace(name="engine"),
        "",
        media,
        None,
    )
    assert await adapter.health_check()
    grants.clear()
    with pytest.raises(RpcError) as denied:
        await adapter.chat_completion([{"role": "user", "content": "private"}])
    assert denied.value.code == ErrorCode.PERMISSION_DENIED
    with pytest.raises(RpcError) as denied:
        await adapter.describe_image(b"private")
    assert denied.value.code == ErrorCode.PERMISSION_DENIED
    media.stage_core_files.assert_not_called()
    session.call.assert_awaited_once()
