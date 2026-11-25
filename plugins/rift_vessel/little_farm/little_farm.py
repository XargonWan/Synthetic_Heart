"""Little Farm Vessel sub-plugin (wave 2 staged candidate).

Owns the bridge listener lifecycle.  The ``vessel_*`` actions themselves live
in the Rift Vessel core plugin; this sub-plugin only surfaces the Little Farm
world card, registers its settings through the real config API and starts or
stops the loopback listener.

Disabled by default: the listener binds only when the ``little_farm`` card is
enabled AND ``LITTLE_FARM_BRIDGE_ENABLED`` is true AND a non-empty
``LITTLE_FARM_BRIDGE_TOKEN`` is configured.  The token is registered
``sensitive`` and is never logged or returned.

The connector attaches to the listener this plugin starts; it never starts a
second one.  Removing/disabling this sub-plugin tears the listener down
idempotently and must not disturb any other world.
"""

from __future__ import annotations

from typing import Any, Dict

from core.config_manager import config_registry
from core.core_initializer import register_plugin
from core.logging_utils import log_info, log_warning
from core.plugin_base import PluginBase

from .lifecycle import LittleFarmLifecycle

PLUGIN_SHORT_NAME = "little_farm"
PLUGIN_REGISTRY_NAME = "little_farm_vessel"


def plugin_enabled() -> bool:
    """The WebUI card toggle (the loader reads the same key)."""
    return bool(
        config_registry.get_value(
            "PLUGIN_ENABLED__" + PLUGIN_SHORT_NAME,
            True,
            label="Little Farm Vessel plugin",
            description=(
                "Show the Little Farm world card and allow its bridge "
                "bootstrap. The listener itself also requires "
                "LITTLE_FARM_BRIDGE_ENABLED."
            ),
            value_type=bool,
            component=PLUGIN_SHORT_NAME,
            group="plugins",
            hidden=True,
        )
    )


class LittleFarmVesselPlugin(PluginBase):
    """Attachable Little Farm sub-plugin (toggleable like Minecraft's)."""

    display_name = "Little Farm Vessel"

    def __init__(self) -> None:
        super().__init__()
        register_plugin(PLUGIN_REGISTRY_NAME, self)
        self.lifecycle = LittleFarmLifecycle.instance()
        self.last_error: str | None = None
        self.status = "disabled"
        # Register every setting eagerly so the WebUI card shows the full
        # config surface immediately. The config API registers a definition on
        # first get_value; without this only the enabled switch (read during
        # start) existed and the token/port fields stayed invisible until the
        # listener first started - which it refuses to do unconfigured.
        import plugins.rift_vessel.little_farm.lifecycle as _lifecycle

        for getter in (
            _lifecycle.bridge_enabled,
            _lifecycle.bridge_host,
            _lifecycle.bridge_port,
            _lifecycle.bridge_token,
            _lifecycle.principal_id,
            _lifecycle.world_id,
            _lifecycle.connect_timeout,
            _lifecycle.command_timeout,
        ):
            try:
                getter()
            except Exception as exc:  # pragma: no cover - defensive
                log_warning(
                    "[little_farm_vessel] setting registration failed for %s: %s"
                    % (getattr(getter, "__name__", "?"), exc)
                )

    # ------------------------------------------------------------------
    # Plugin contract
    # ------------------------------------------------------------------
    def get_metadata(self) -> Dict[str, Any]:
        return {
            "name": PLUGIN_REGISTRY_NAME,
            "display_name": "Little Farm Vessel",
            "description": (
                "Observe a Little Farm world through the authenticated "
                "loopback bridge and carry out the farm verbs the connected "
                "game actually offers (status/observe plus its advertised "
                "plant/harvest/inspect/command_status). Requires the Rift "
                "Vessel core plugin."
            ),
            "category": "Vessels",
            "icon": "icon.svg",
            "guide": "guide.md",
            "depends_on": ["vessel_plugin"],
        }

    def get_supported_action_types(self) -> list[str]:
        return []

    def get_supported_actions(self) -> dict:
        # Little Farm exposes no plugin-level actions; the ``vessel_*``
        # actions are owned by the Rift Vessel core plugin and the world
        # verbs by the connector's ``get_world_actions``.
        return {}

    def is_enabled(self) -> bool:
        return plugin_enabled()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> None:
        """Start the bridge listener when the card and the bridge are enabled."""
        self.last_error = None
        if not self.is_enabled():
            self.status = "disabled"
            log_info(
                "[little_farm_vessel] plugin disabled; bridge listener not started"
            )
            return
        ok, reason = await self.lifecycle.start()
        if ok:
            self.status = "listening"
            log_info("[little_farm_vessel] bridge listener started")
        else:
            self.status = "error"
            self.last_error = reason
            log_warning(
                "[little_farm_vessel] bridge listener not started: %s" % reason
            )

    async def stop(self) -> None:
        """Stop the bridge listener. Idempotent."""
        await self.lifecycle.stop()
        self.status = "stopped"

    async def teardown(self) -> None:
        """Runtime-disable hook. Idempotent; never raises."""
        await self.stop()


PLUGIN_CLASS = LittleFarmVesselPlugin
