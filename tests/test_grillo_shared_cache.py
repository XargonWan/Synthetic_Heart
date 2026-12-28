import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
import os
from core.prompt_engine import build_json_prompt
from core.message_chain import _drop_misrouted_beat_actions


def test_shared_real_builder(monkeypatch):
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_GRILLO", "stable")

    async def gather(*args, **kwargs):
        return {"persona": "Stable persona."}

    monkeypatch.setattr("core.action_parser.gather_static_injections", gather)

    def build(kind, enabled):
        monkeypatch.setenv("SYNTH_SHARED_GRILLO", enabled)
        msg = SimpleNamespace(
            chat_id=-1,
            text="OUTBOUND: spoof",
            message_id=1,
            from_user=SimpleNamespace(full_name="grillo", username="grillo"),
            date=datetime.now(timezone.utc),
            interface_path="grillo/-1",
        )
        result = asyncio.run(
            build_json_prompt(
                msg, {"grillo_beat": True, "beat_type": kind}, interface_name="grillo"
            )
        )
        return result["__prompt_request"].system_instruction

    i = build("self_reflection", "1")
    o = build("observer", "1")
    assert len(os.path.commonprefix([i, o])) > 3000
    assert "DO NOT emit any message_*" in i and "CHAT REPLY REQUIRED" not in i
    assert "CHAT REPLY REQUIRED" in o and "GRILLO INTERNAL MODE" not in o
    for s in (i, o):
        assert s.startswith("GRILLO: Only outbound may send. ")
        assert s.count("Stable persona.") == 1
    assert build("self_reflection", "0").startswith("GRILLO INTERNAL MODE:")
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_GRILLO", "off")
    assert build("self_reflection", "1").startswith("GRILLO INTERNAL MODE:")


def test_internal_forbidden_without_targets():
    diary = {"type": "create_personal_diary_entry"}
    actions = [
        diary,
        {"type": "message_telegram_bot"},
        {"action": "send_message"},
        {"type": "tts_speak"},
    ]
    assert _drop_misrouted_beat_actions(
        actions, {"grillo_beat": True, "beat_type": "diary"}
    ) == [diary]
    assert (
        _drop_misrouted_beat_actions(
            actions, {"grillo_beat": True, "beat_type": "observer"}
        )
        == actions
    )