"""Test for the chat-activity hook of ``chat_context_manager.add_message_to_context``
(which refreshes ``interface_paths`` since the interface_path migration)."""

import pytest
from unittest.mock import AsyncMock, patch


@pytest.mark.asyncio
async def test_add_message_to_context_touches_the_interface_path(monkeypatch):
    """Chat activity lives in ``interface_paths``: every message refreshes it."""
    from core.chat_context_manager import add_message_to_context

    touched = AsyncMock(return_value=None)
    with (
        patch("core.interface_paths.touch_interface_path", touched),
        patch(
            "core.chat_history_cache.save_chat_message", AsyncMock(return_value=True)
        ),
    ):
        await add_message_to_context(
            interface_path="telegram_bot/5551234567",
            message_text="hello",
            sender_name="Alice",
            sender_id="5551234567",
        )

    touched.assert_awaited_once_with("telegram_bot/5551234567")
