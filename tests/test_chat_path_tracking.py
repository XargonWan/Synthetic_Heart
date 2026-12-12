"""Tests for the chat_id -> interface_path map in ``core.recent_chats`` and for
the chat-activity hook of ``chat_context_manager.add_message_to_context``
(which refreshes ``interface_paths`` since the interface_path migration)."""

import pytest
from unittest.mock import AsyncMock, patch

import core.recent_chats as recent_chats


def test_set_chat_path_saves_only_on_change(monkeypatch):
    saves = {"count": 0}

    monkeypatch.setattr(recent_chats, "chat_path_map", {})
    monkeypatch.setattr(
        recent_chats,
        "_save_chat_paths",
        lambda: saves.__setitem__("count", saves["count"] + 1),
    )

    recent_chats.set_chat_path(123, "telegram_bot/123")
    assert recent_chats.get_chat_path(123) == "telegram_bot/123"
    assert saves["count"] == 1

    # Same mapping again -> no redundant disk write
    recent_chats.set_chat_path(123, "telegram_bot/123")
    assert saves["count"] == 1

    # Changed mapping -> persisted
    recent_chats.set_chat_path(123, "telegram_bot/123/456")
    assert recent_chats.get_chat_path("123") == "telegram_bot/123/456"
    assert saves["count"] == 2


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
