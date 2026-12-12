import pytest
from plugins.grillo.grillo_impl import GrilloPlugin


class FakeHistoryEvaluator:
    def __init__(self):
        self.called = []

    async def evaluate_history(self, path, entries=5):
        self.called.append((path, entries))
        return f"[History Evaluator] Recent messages for {path}\n1. User: hi"


def _recent_paths(monkeypatch, *paths: str) -> None:
    """Make ``core.interface_paths`` report these interface paths, newest first."""

    async def fake_recent(limit=5):
        return [{"interface_path": p} for p in paths]

    monkeypatch.setattr("core.interface_paths.get_recent_interface_paths", fake_recent)


@pytest.mark.asyncio
async def test_grillo_skips_chats_with_last_message_from_synth(monkeypatch):
    # Prepare the recent interface paths to return two chats
    _recent_paths(monkeypatch, "telegram_bot/1", "telegram_bot/2")

    # get_last_message: synth for first, user for second
    async def fake_get_last_message(path):
        if path.endswith("/1") or path.endswith("/1"):
            return {"sender_name": "self", "sender_id": "self", "text": "I said this"}
        return {"sender_name": "Alice", "sender_id": "42", "text": "Hello"}

    monkeypatch.setattr(
        "core.chat_history_cache.get_last_message", fake_get_last_message
    )

    gp = GrilloPlugin()
    gp.history_evaluator = FakeHistoryEvaluator()

    prompt = await gp._create_memory_consolidation_prompt()
    # Should have used chat 2's history
    assert "Recent messages for telegram_bot/2" in prompt
    assert "telegram_bot/1" not in prompt


@pytest.mark.asyncio
async def test_memory_consolidation_prompt_is_first_person_journaling(monkeypatch):
    # The prompt should ask for first-person felt journaling, not a detached
    # third-person summary/synthesis (the old "analyst" framing read clinical).
    gp = GrilloPlugin()
    gp.history_evaluator = FakeHistoryEvaluator()

    prompt = await gp._create_memory_consolidation_prompt()
    assert "first person" in prompt
    assert "create_personal_diary_entry" in prompt
    assert "context_tags" in prompt
    # Must not slip back into the detached analyst framing.
    assert "the assistant's" not in prompt
    assert "Power Rangers" not in prompt
    assert "identify recurring patterns" not in prompt


@pytest.mark.asyncio
async def test_create_beat_prompt_prefers_builtin_memory_consolidation_prompt(
    monkeypatch,
):
    gp = GrilloPlugin()
    gp.history_evaluator = FakeHistoryEvaluator()

    class StaleMemoryPlugin:
        async def build_prompt(self):
            return "stale plugin prompt"

    gp.beat_plugins["memory_consolidation"] = StaleMemoryPlugin()

    prompt = await gp._create_beat_prompt("memory_consolidation")

    assert prompt is not None
    assert prompt != "stale plugin prompt"
    assert "context_tags" in prompt
    assert "interaction_summary" in prompt


@pytest.mark.asyncio
async def test_grillo_uses_trainer_chat_even_if_last_is_synth(monkeypatch):
    from core.interfaces_registry import get_interface_registry

    _recent_paths(monkeypatch, "telegram_bot/10")

    async def fake_get_last_message(path):
        return {"sender_name": "self", "sender_id": "self", "text": "I said this"}

    monkeypatch.setattr(
        "core.chat_history_cache.get_last_message", fake_get_last_message
    )

    # Mark chat 10 as trainer for telegram_bot
    reg = get_interface_registry()
    reg.set_trainer_id("telegram_bot", 10)

    gp = GrilloPlugin()
    gp.history_evaluator = FakeHistoryEvaluator()

    prompt = await gp._create_memory_consolidation_prompt()
    assert "Recent messages for telegram_bot/10" in prompt


@pytest.mark.asyncio
async def test_grillo_allows_webui_chat(monkeypatch):
    _recent_paths(monkeypatch, "synth_webui/99")

    async def fake_get_last_message(path):
        return {"sender_name": "self", "sender_id": "self", "text": "I said this"}

    monkeypatch.setattr(
        "core.chat_history_cache.get_last_message", fake_get_last_message
    )

    gp = GrilloPlugin()
    gp.history_evaluator = FakeHistoryEvaluator()

    prompt = await gp._create_memory_consolidation_prompt()
    assert "Recent messages for synth_webui/99" in prompt
