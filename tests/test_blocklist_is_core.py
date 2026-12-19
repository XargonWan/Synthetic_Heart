"""The blocklist is Core: the Core asks it about every sender, so it cannot be switched off."""

from core.core_initializer import CORE_PLUGIN_SHORT_NAMES, CoreInitializer


def test_the_blocklist_cannot_be_switched_off() -> None:
    assert "blocklist" in CORE_PLUGIN_SHORT_NAMES
    assert CoreInitializer.is_core_plugin("blocklist")
