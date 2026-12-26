"""Regression: an extension interface must be dispatchable for non-message actions.

``RemoteInterface.get_interface_id`` is a regular instance method. The plugin
dispatch loop used to resolve it on the *class* and call it with no instance,
which raised ``TypeError: ... missing 1 required positional argument: 'self'``
for every action an extension interface declares (e.g. ``radio_speak``).
"""

from __future__ import annotations

import pytest

import core.action_parser as action_parser


class _InstanceMethodInterface:
    """Mimics ``RemoteInterface``: ``get_interface_id`` needs ``self``."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def get_interface_id(self) -> str:
        return "radio_host"

    def get_supported_actions(self) -> dict:
        return {"radio_speak": {"description": "speak"}}

    async def execute_action(self, action: dict, context: dict, bot, original_message):
        self.calls.append(action)
        return {"ok": True}


@pytest.mark.asyncio
async def test_instance_method_interface_id_does_not_raise(monkeypatch) -> None:
    iface = _InstanceMethodInterface()
    monkeypatch.setattr(action_parser, "_plugins_for", lambda _t: [iface])

    action = {
        "type": "radio_speak",
        "payload": {"text": "hi", "interface_path": "radio_host/-2"},
    }
    result = await action_parser._handle_plugin_action(action, {}, None, None)

    assert iface.calls, "the interface must receive the action"
    assert result == {"ok": True}
