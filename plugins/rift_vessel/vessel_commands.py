"""The ``/rift`` command: look at and enter the Rift Vessel's worlds from any chat.

The Vessel announces its own command (and its line in ``/help``); the Core's command
registry does not know it. ``/rift join minecraft`` enters a world, ``/rift logout`` leaves it.
"""

from __future__ import annotations

from typing import Any

from core.command_registry import register_command
from core.logging_utils import log_debug


def _get_vessel_plugin() -> Any | None:
    """Return the loaded Rift Vessel core component, or ``None``. Fully guarded."""
    try:
        from core.core_initializer import PLUGIN_REGISTRY

        return PLUGIN_REGISTRY.get("vessel_plugin")
    except Exception as exc:  # pragma: no cover - defensive
        log_debug(f"[command_registry] vessel plugin lookup failed: {exc}")
        return None


async def rift_command(*args) -> str:
    """Inspect and control the Rift Vessel embodiment layer.

    Usage:
        /rift status         Show active connector + available connectors.
        /rift join [world]   Enter a world (open a Vessel session).
        /rift logout         Leave the current world (close the session).
    """
    sub = args[0].lower() if args else "status"

    if sub == "status":
        return await _vessel_status_command()
    if sub == "join":
        world = args[1] if len(args) > 1 else None
        return await _vessel_join_command(world)
    if sub == "logout":
        return await _vessel_logout_command()

    return (
        "❌ Use:\n"
        "`/rift status` – show connectors and connection state\n"
        "`/rift join [world]` – enter a world (open a session)\n"
        "`/rift logout` – leave the current world (close the session)"
    )


async def _vessel_status_command() -> str:
    """Report the active connector, available connectors and live state."""
    try:
        from core.config_manager import config_registry
        from core.vessel_registry import VESSEL_REGISTRY

        active = config_registry.get_value("ACTIVE_VESSEL", "disabled") or "disabled"
        available = VESSEL_REGISTRY.get_available_connectors()

        lines = ["🌀 *Rift Vessel*", f"Active: `{active}`"]
        if available:
            lines.append("Available connectors:")
            for name in available:
                meta = VESSEL_REGISTRY.get_connector_meta(name) or {}
                label = meta.get("label") or name
                lines.append(f"  • `{name}` — {label}")
        else:
            lines.append("_No connectors registered._")

        instance = (
            VESSEL_REGISTRY.get_instance(str(active)) if active != "disabled" else None
        )
        if instance is not None:
            connected = bool(getattr(instance, "is_connected", False))
            lines.append(f"Connection: {'🟢 connected' if connected else '⚪ idle'}")

        return "\n".join(lines)
    except Exception as e:
        log_debug(f"[command_registry] Error in vessel status: {e}")
        return f"❌ Error handling vessel command: {e}"


def _resolve_vessel_world(plugin: Any, requested: str | None) -> tuple[str | None, str]:
    """Resolve which world ``/rift join`` should enter.

    Returns ``(world, message)``. When ``world`` is ``None`` the ``message``
    explains why (no world enabled, or an ambiguous choice among several).
    Keyword-free and fully guarded — resolution is purely structural (the set
    of enabled worlds + the configured active connector).
    """
    try:
        enabled = plugin._enabled_worlds()
    except Exception as exc:  # pragma: no cover - defensive
        log_debug(f"[command_registry] enabled-worlds lookup failed: {exc}")
        enabled = []

    if requested:
        if enabled and requested not in enabled:
            choices = ", ".join(f"`{w}`" for w in enabled) or "(none enabled)"
            return None, f"❌ World `{requested}` is not enabled. Available: {choices}"
        return requested, ""

    if not enabled:
        return None, "❌ No Vessel world is enabled. Enable one from the WebUI first."

    try:
        from core.config_manager import config_registry

        active = str(
            config_registry.get_value("ACTIVE_VESSEL", "disabled") or "disabled"
        )
    except Exception:
        active = "disabled"

    if active in enabled:
        return active, ""
    if len(enabled) == 1:
        return enabled[0], ""

    choices = ", ".join(f"`{w}`" for w in enabled)
    return (
        None,
        f"❌ Multiple worlds enabled — pick one: `/rift join <world>` ({choices})",
    )


async def _vessel_join_command(requested: str | None) -> str:
    """Enter a world by delegating to the Vessel plugin's ``connect_world``."""
    plugin = _get_vessel_plugin()
    if plugin is None or not hasattr(plugin, "connect_world"):
        return "❌ Rift Vessel plugin is not available."

    world, message = _resolve_vessel_world(plugin, requested)
    if world is None:
        return message

    try:
        result = await plugin.connect_world(connector_name=world)
    except Exception as exc:
        log_debug(f"[command_registry] vessel join failed: {exc}")
        return f"❌ Could not enter `{world}`: {exc}"

    if getattr(result, "ok", False):
        detail = getattr(result, "detail", "") or ""
        if detail == "already_connected":
            return f"🌀 Already embodied in `{world}`."
        return f"🌀 Entered world `{world}`."
    detail = getattr(result, "detail", None) or "connect_failed"
    return f"❌ Could not enter `{world}`: {detail}"


async def _vessel_logout_command() -> str:
    """Leave the current world by delegating to ``disconnect_world``."""
    plugin = _get_vessel_plugin()
    if plugin is None or not hasattr(plugin, "disconnect_world"):
        return "❌ Rift Vessel plugin is not available."

    try:
        world = plugin._connected_world()
    except Exception as exc:  # pragma: no cover - defensive
        log_debug(f"[command_registry] connected-world lookup failed: {exc}")
        world = None

    if not world:
        return "⚪ No active Vessel session to close."

    try:
        result = await plugin.disconnect_world(connector_name=world)
    except Exception as exc:
        log_debug(f"[command_registry] vessel logout failed: {exc}")
        return f"❌ Could not leave `{world}`: {exc}"

    if getattr(result, "ok", False):
        return f"🚪 Left world `{world}` and closed the session."
    detail = getattr(result, "detail", None) or "disconnect_failed"
    return f"❌ Could not leave `{world}`: {detail}"


def register_rift_command() -> None:
    """Announce ``/rift`` to the command registry (and to ``/help``)."""
    register_command(
        "rift",
        rift_command,
        usage="/rift status|join [world]|logout",
        description="Rift Vessel: see the worlds, enter one (e.g. `/rift join minecraft`) or leave it",
    )
