from core.transport_layer import _attempt_recover_actions_from_text


def test_recovery_skips_without_interface_path():
    original_text = '... "type":"message_telegram_bot" "payload": {"text": "Hello without interface"} ...'
    found = {"actions": []}
    metadata = {}

    _attempt_recover_actions_from_text(original_text, found, metadata)

    # Should not recover because interface_path is required for message_* heuristics
    assert found["actions"] == []


def test_recovery_with_valid_interface_path_creates_metadata(monkeypatch):
    # Ensure the core_initializer declares message_telegram_bot as available

    monkeypatch.setattr(
        "core.core_initializer.core_initializer.actions_block",
        {"available_actions": {"message_telegram_bot": {}}},
    )

    original_text = 'noise "type":"message_telegram_bot" "payload": {"text": "Ciao","interface_path": "telegram_bot/-123"} tail'
    found = {"actions": []}
    metadata = {}

    _attempt_recover_actions_from_text(original_text, found, metadata)

    assert len(found["actions"]) == 1
    recovered = found["actions"][0]
    assert recovered["type"] == "message_telegram_bot"
    assert recovered["payload"]["text"] == "Ciao"
    assert recovered["payload"]["interface_path"] == "telegram_bot/-123"
    assert recovered.get("metadata", {}).get("heuristic_recovery") is True


def test_recovery_does_not_resend_prompt_example_when_reply_present(monkeypatch):
    # The output echoes the prompt's example payload; the real reply is already
    # parsed as a message action, so nothing must be recovered from the noise.
    monkeypatch.setattr(
        "core.core_initializer.core_initializer.actions_block",
        {"available_actions": {"send_message": {}}},
    )
    original_text = (
        'example {"actions": [{"type": "send_message", "payload": '
        '{"text": "Your reply text here", "interface_path": "synth_webui/a"}}]} '
        "real reply follows"
    )
    found = {
        "actions": [
            {
                "type": "message_synth_webui",
                "payload": {"text": "Ciao", "interface_path": "synth_webui/a"},
            }
        ]
    }

    _attempt_recover_actions_from_text(original_text, found, {})

    assert len(found["actions"]) == 1


def test_recovery_still_recovers_message_for_uncovered_chat(monkeypatch):
    # Two message actions: one parsed, the other corrupted and aimed at a chat
    # nothing covers yet. That one must still be recovered.
    monkeypatch.setattr(
        "core.core_initializer.core_initializer.actions_block",
        {"available_actions": {"message_telegram_bot": {}}},
    )
    original_text = (
        'noise "type":"message_telegram_bot" "payload": '
        '{"text": "Ciao","interface_path": "telegram_bot/-123"} tail'
    )
    found = {
        "actions": [
            {
                "type": "message_synth_webui",
                "payload": {"text": "Hey", "interface_path": "synth_webui/a"},
            }
        ]
    }

    _attempt_recover_actions_from_text(original_text, found, {})

    assert len(found["actions"]) == 2
    assert found["actions"][1]["payload"]["interface_path"] == "telegram_bot/-123"
