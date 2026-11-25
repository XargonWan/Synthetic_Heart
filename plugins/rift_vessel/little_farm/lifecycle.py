"""Little Farm bridge listener lifecycle (wave 2 staged candidate).

The game is the WebSocket **client** and Synth's listener is the **server** on
loopback, so the listener must already be listening before Synth's
``vessel_connect`` runs.  This module owns that single listener instance; the
connector (:mod:`plugins.rift_vessel.little_farm.connector`) attaches to it and
never starts a second one, and no parallel message queue is created.

Disabled by default and fail-closed: the listener binds only when
``LITTLE_FARM_BRIDGE_ENABLED`` is true *and* a non-empty
``LITTLE_FARM_BRIDGE_TOKEN`` is configured.  The token is registered as a
sensitive config key and is never logged, returned in ``last_error``, or put in
a result payload.

No SyntH core initializer, database, store or live instance is imported here.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional, Tuple

from core.config_manager import config_registry
from core.logging_utils import log_info, log_warning

from .listener import LittleFarmListener

CONFIG_COMPONENT = "little_farm_vessel"
CONFIG_GROUP = "vessels"

TOKEN_KEY = "LITTLE_FARM_BRIDGE_TOKEN"
ENABLED_KEY = "LITTLE_FARM_BRIDGE_ENABLED"
HOST_KEY = "LITTLE_FARM_BRIDGE_HOST"
PORT_KEY = "LITTLE_FARM_BRIDGE_PORT"
PRINCIPAL_KEY = "LITTLE_FARM_PRINCIPAL_ID"
WORLD_ID_KEY = "LITTLE_FARM_WORLD_ID"
CONNECT_TIMEOUT_KEY = "LITTLE_FARM_CONNECT_TIMEOUT"
COMMAND_TIMEOUT_KEY = "LITTLE_FARM_COMMAND_TIMEOUT"


def _setting(key: str, default: Any, **meta: Any) -> Any:
    """Read a Little Farm setting through the repository's real config API."""
    return config_registry.get_value(
        key, default, component=CONFIG_COMPONENT, group=CONFIG_GROUP, **meta
    )


def bridge_enabled() -> bool:
    return bool(
        _setting(
            ENABLED_KEY,
            False,
            label="Little Farm bridge listener",
            description=(
                "Bind the Little Farm loopback bridge listener so the farm "
                "game can connect to Synth. Disabled by default."
            ),
            value_type=bool,
            advanced=True,
        )
    )


def bridge_host() -> str:
    return str(
        _setting(
            HOST_KEY,
            "127.0.0.1",
            label="Little Farm bridge host",
            description="Loopback bind address. Non-loopback is refused by the listener.",
            value_type=str,
            advanced=True,
        )
    )


def bridge_port() -> int:
    return int(
        _setting(
            PORT_KEY,
            0,
            label="Little Farm bridge port",
            description=(
                "TCP port for the loopback listener. 0 picks an ephemeral port "
                "(fixtures); configure an explicit approved port for production."
            ),
            value_type=int,
            advanced=True,
            constraints={"min": 0, "max": 65535},
        )
    )


def bridge_token() -> str:
    """The dedicated bearer token. Never logged or surfaced."""
    return str(
        _setting(
            TOKEN_KEY,
            "",
            label="Little Farm bridge token",
            description=(
                "Dedicated bearer token for the Little Farm bridge. Sensitive: "
                "never displayed or logged. Empty refuses to bind."
            ),
            value_type=str,
            sensitive=True,
        )
    )


def principal_id() -> str:
    return str(
        _setting(
            PRINCIPAL_KEY,
            "synth",
            label="Little Farm bridge principal",
            description="Principal id that scopes the bridge ledger and session.",
            value_type=str,
            advanced=True,
        )
    )


def world_id() -> str:
    return str(
        _setting(
            WORLD_ID_KEY,
            "little-farm",
            label="Little Farm bridge world label",
            description="Default world label used before the game hello arrives.",
            value_type=str,
            advanced=True,
        )
    )


def connect_timeout() -> float:
    return float(
        _setting(
            CONNECT_TIMEOUT_KEY,
            30.0,
            label="Little Farm connect timeout",
            description="Seconds to wait for the farm game hello when attaching.",
            value_type=float,
            advanced=True,
        )
    )


def command_timeout() -> float:
    return float(
        _setting(
            COMMAND_TIMEOUT_KEY,
            30.0,
            label="Little Farm command timeout",
            description="Seconds to wait for a terminal command result.",
            value_type=float,
            advanced=True,
        )
    )


class LittleFarmLifecycle:
    """Singleton owner of the one Little Farm bridge listener."""

    _instance: "Optional[LittleFarmLifecycle]" = None

    def __init__(self) -> None:
        self._listener: Optional[LittleFarmListener] = None
        # Lazily bound on first use inside a running loop, so a lifecycle
        # built outside a loop never binds the wrong one.
        self._lock: Optional[asyncio.Lock] = None

    @classmethod
    def instance(cls) -> "LittleFarmLifecycle":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset_for_tests(cls) -> None:
        """Drop the singleton (test seam; production never calls this)."""
        cls._instance = None

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    @property
    def listener(self) -> Optional[LittleFarmListener]:
        return self._listener

    @property
    def is_running(self) -> bool:
        return self._listener is not None and self._listener.ready

    @property
    def bound_port(self) -> Optional[int]:
        if self._listener is None:
            return None
        return self._listener.bound_port

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> Tuple[bool, Optional[str]]:
        """Bind the loopback listener once. Never restarts a live instance.

        Concurrent callers are serialized so two tasks cannot both pass the
        ``is_running`` check and bind two listeners.
        """
        if self.is_running:
            return True, None
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            return await self._start_locked()

    async def _start_locked(self) -> Tuple[bool, Optional[str]]:
        if self.is_running:
            return True, None
        if not bridge_enabled():
            return False, (
                "little_farm bridge listener is disabled "
                "(LITTLE_FARM_BRIDGE_ENABLED is false)"
            )
        token = bridge_token()
        if not token:
            return False, (
                "little_farm bridge token is not configured "
                "(LITTLE_FARM_BRIDGE_TOKEN is empty); refusing to bind"
            )
        host = bridge_host()
        port = bridge_port()
        try:
            listener = LittleFarmListener(
                token=token,
                principal_id=principal_id(),
                host=host,
                port=port,
                world_id=world_id(),
            )
        except Exception as exc:
            return False, "little_farm listener configuration refused: %s" % exc
        try:
            await listener.start()
        except Exception as exc:
            return False, "little_farm listener failed to bind %s:%s: %s" % (
                host,
                port,
                exc,
            )
        self._listener = listener
        log_info(
            "[little_farm] bridge listener bound on %s:%d"
            % (listener.host, listener.bound_port)
        )
        return True, None

    async def stop(self) -> None:
        """Stop the listener. Idempotent."""
        listener, self._listener = self._listener, None
        if listener is None:
            return
        try:
            await listener.stop()
            log_info("[little_farm] bridge listener stopped")
        except Exception as exc:  # pragma: no cover - defensive boundary
            log_warning("[little_farm] bridge listener stop failed: %s", exc)

    async def wait_for_session(self, timeout: float) -> Optional[Dict[str, Any]]:
        """Wait (bounded) for the farm game to complete its hello handshake."""
        listener = self._listener
        if listener is None:
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, float(timeout))
        while True:
            session = listener.session
            if session is not None:
                return dict(session)
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(0.05)
