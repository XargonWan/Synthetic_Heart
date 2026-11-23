"""Authenticated Little Farm WebSocket listener (protocol v1, wave 1).

Implements the Python half of the parent-owned frozen wire in ``PROTOCOL.md``:

* fail-closed bearer-token gate *before* the WebSocket upgrade,
* loopback bind with an ephemeral or configured port,
* single active game per listener (a second connection is refused),
* results bound to socket + session + world epoch + intent + attempt,
* ``accepted``/``running`` never settle a mutation,
* local ``unknown`` on timeout with the intent retained (no silent replay),
* per-socket pending cleanup on disconnect.

No SyntH core imports, no Vessel discovery, no gameplay dispatch: wave 1 is
transport and lifecycle only.  Gameplay verbs are forwarded to the connected
client; the candidate game stub decides what they mean.
"""

from __future__ import annotations

import asyncio
import copy
import hmac
import ipaddress
import json
import logging
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Set

from websockets.asyncio.server import Server, serve
from websockets.exceptions import ConnectionClosed

from . import protocol
from .protocol import ProtocolError

__all__ = ["LittleFarmListener"]

_CLOSE_POLICY_VIOLATION = 1002
_CLOSE_WORLD_BUSY = 1008


@dataclass
class _Pending:
    """One in-flight logical intent, bound to the socket that owns it."""

    intent_id: str
    fingerprint: str
    attempt_id: str
    conn: Any
    session_id: str
    epoch: str
    world_id: str
    future: asyncio.Future
    created: float = field(default_factory=lambda: asyncio.get_running_loop().time())


def _validate_host(host: str) -> None:
    """Fail closed unless ``host`` is a loopback address (protocol v1)."""
    if host == "localhost":
        return
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError(
            "host must be a loopback address (127.0.0.0/8, ::1 or localhost)"
        ) from exc
    if not address.is_loopback:
        raise ValueError(
            "non-loopback host refused: %s (plain ws is loopback-only in v1)" % host
        )


class LittleFarmListener:
    """WebSocket listener for one Little Farm world.

    ``token`` must be a non-empty dedicated bridge token.  An empty token is a
    startup error (fail closed).  ``host`` defaults to loopback; production
    exposure is a parent integration decision.
    """

    def __init__(
        self,
        token: str,
        principal_id: str = "synth",
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        world_id: str = "fixture",
        world_epoch: Optional[str] = None,
        game_build: str = "little-farm",
        capabilities: Optional[list] = None,
        command_timeout: float = 30.0,
        handshake_timeout: float = 10.0,
        max_intents: int = 256,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        if not isinstance(token, str) or token == "":
            raise ValueError("little_farm bridge token must be a non-empty string")
        if not isinstance(principal_id, str) or not principal_id:
            raise ValueError("principal_id must be a non-empty string")
        if not isinstance(host, str) or not host:
            raise ValueError("host must be a non-empty string")
        if not isinstance(port, int) or port < 0 or port > 65535:
            raise ValueError("port must be an integer in 0..65535")
        _validate_host(host)
        for name, value in (
            ("command_timeout", command_timeout),
            ("handshake_timeout", handshake_timeout),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or float(value) <= 0.0
            ):
                raise ValueError("%s must be a finite positive number" % name)
        if (
            isinstance(max_intents, bool)
            or not isinstance(max_intents, int)
            or max_intents < 1
            or max_intents > 1_000_000
        ):
            raise ValueError("max_intents must be an integer in 1..1000000")

        self._token = token
        self.principal_id = principal_id
        self.host = host
        self.port = port
        self.world_id = world_id
        self.world_epoch = world_epoch or ("epoch-" + uuid.uuid4().hex)
        self.game_build = game_build
        self.capabilities = list(capabilities or ["status", "command_status"])
        self.command_timeout = float(command_timeout)
        self.handshake_timeout = float(handshake_timeout)
        self.max_intents = int(max_intents)
        self._logger = logger or logging.getLogger("little_farm.listener")

        self._server: Optional[Server] = None
        self._ready = asyncio.Event()
        self._stopped = False
        self._active_conn: Any = None
        self._active_session: Optional[Dict[str, Any]] = None
        self._connections: Set[Any] = set()
        self._pending: Dict[str, _Pending] = {}
        self._completed: Dict[str, Dict[str, Any]] = {}
        self._intent_fp: Dict[str, str] = {}
        self._intent_scope: Dict[str, Dict[str, str]] = {}
        self.rejected_frames = 0

    # ------------------------------------------------------------------
    # Readiness / introspection
    # ------------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return self._server is not None and self._ready.is_set()

    @property
    def running(self) -> bool:
        return self.ready

    @property
    def bound_port(self) -> int:
        """Actual bound port (useful when constructed with port=0)."""
        if self._server is not None:
            sockets = getattr(self._server, "sockets", None) or []
            if sockets:
                return int(sockets[0].getsockname()[1])
        return self.port

    @property
    def session(self) -> Optional[Dict[str, Any]]:
        """Snapshot of the active game session, or ``None``."""
        if self._active_session is None:
            return None
        return {
            "session_id": self._active_session["session_id"],
            "world_id": self._active_session["world_id"],
            "world_epoch": self._active_session["epoch"],
            "game_build": self._active_session["game_build"],
            "capabilities": list(self._active_session["capabilities"]),
        }

    @property
    def pending_intents(self) -> Set[str]:
        return set(self._pending)

    @property
    def completed_intents(self) -> Set[str]:
        return set(self._completed)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def start(self) -> "LittleFarmListener":
        """Bind and serve.  Returns ``self`` so it can be awaited inline."""
        if self._server is not None:
            return self
        self._stopped = False
        self._server = await serve(
            self._handle_connection,
            self.host,
            self.port,
            process_request=self._process_request,
            max_size=protocol.MAX_FRAME_BYTES,
            ping_interval=20.0,
            ping_timeout=20.0,
            close_timeout=5.0,
            logger=self._logger,
        )
        self.port = self.bound_port
        self._ready.set()
        self._logger.info(
            "little_farm listener bound %s:%d", self.host, self.port
        )
        return self

    async def stop(self) -> None:
        """Close all game sockets and the listener; resolve pending as unknown."""
        self._stopped = True
        self._ready.clear()
        for conn in list(self._connections):
            await self._safe_close(conn, 1000, "listener stopped")
        server, self._server = self._server, None
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:  # pragma: no cover - defensive
                pass
        self._active_conn = None
        self._active_session = None
        self._drop_pending(None, all_sockets=True)

    # ------------------------------------------------------------------
    # Authentication gate (pre-upgrade)
    # ------------------------------------------------------------------
    def _process_request(self, connection, request):
        """Refuse missing/wrong bearer tokens before the WebSocket upgrade."""
        if self._stopped or self._server is None:
            return connection.respond(503, "listener stopped")
        supplied = request.headers.get("Authorization", "")
        expected = "Bearer " + self._token
        if not supplied or not hmac.compare_digest(supplied, expected):
            self._logger.warning("refused unauthenticated upgrade attempt")
            return connection.respond(401, "unauthorized")
        return None

    # ------------------------------------------------------------------
    # Connection handling
    # ------------------------------------------------------------------
    async def _handle_connection(self, conn) -> None:
        if self._active_conn is not None:
            # Single active game per listener: never silently steal a live one.
            await self._safe_close(conn, _CLOSE_WORLD_BUSY, "world busy")
            return
        self._active_conn = conn
        self._connections.add(conn)
        session: Optional[Dict[str, Any]] = None
        try:
            raw = await asyncio.wait_for(conn.recv(), timeout=self.handshake_timeout)
            hello = protocol.validate_hello(protocol.parse_frame(raw))
            session = {
                "session_id": uuid.uuid4().hex,
                "epoch": hello["world_epoch"],
                "world_id": hello["world_id"],
                "game_build": hello["game_build"],
                "capabilities": list(hello["capabilities"]),
            }
            self._active_session = session
            await conn.send(
                json.dumps(
                    {
                        "type": "welcome",
                        "protocol": protocol.PROTOCOL_VERSION,
                        "session_id": session["session_id"],
                        "principal_id": self.principal_id,
                    }
                )
            )
            async for raw in conn:
                await self._on_frame(conn, session, raw)
        except asyncio.TimeoutError:
            await self._safe_close(conn, _CLOSE_POLICY_VIOLATION, "handshake timeout")
        except ProtocolError as exc:
            self.rejected_frames += 1
            await self._safe_close(conn, _CLOSE_POLICY_VIOLATION, exc.code)
        except ConnectionClosed:
            pass
        except Exception as exc:  # pragma: no cover - defensive boundary
            self._logger.debug("connection handler error: %r", exc)
            await self._safe_close(conn, 1011, "listener error")
        finally:
            self._connections.discard(conn)
            if self._active_conn is conn:
                self._active_conn = None
                self._active_session = None
            self._drop_pending(conn)

    async def _on_frame(self, conn, session: Dict[str, Any], raw: Any) -> None:
        try:
            frame = protocol.validate_result(protocol.parse_frame(raw))
        except ProtocolError as exc:
            self.rejected_frames += 1
            await self._safe_close(conn, _CLOSE_POLICY_VIOLATION, exc.code)
            return

        if conn is not self._active_conn or session is not self._active_session:
            self.rejected_frames += 1
            return
        if frame["session_id"] != session["session_id"]:
            self.rejected_frames += 1
            return
        if frame["world_epoch"] != session["epoch"]:
            self.rejected_frames += 1
            return

        intent_id = frame["intent_id"]
        pending = self._pending.get(intent_id)
        if pending is None:
            self.rejected_frames += 1
            return
        if (
            pending.conn is not conn
            or pending.session_id != session["session_id"]
            or pending.epoch != session["epoch"]
            or pending.attempt_id != frame["attempt_id"]
        ):
            self.rejected_frames += 1
            return
        if frame["status"] in protocol.INTERMEDIATE_STATUSES:
            # accepted/running must never free busy ownership or settle.
            return
        self._settle(pending, frame)

    # ------------------------------------------------------------------
    # Result lifecycle
    # ------------------------------------------------------------------
    def _settle(self, pending: _Pending, frame: Dict[str, Any]) -> None:
        self._pending.pop(pending.intent_id, None)
        result = self._result_dict(
            pending.intent_id,
            pending.session_id,
            pending.epoch,
            pending.attempt_id,
            frame["status"],
            frame["ok"],
            frame["detail"],
            frame["data"],
        )
        self._store_completed(pending.intent_id, result)
        self._intent_scope[pending.intent_id] = self._scope_for_pending(pending)
        if not pending.future.done():
            # Concurrent waiters each get their own deep copy.
            pending.future.set_result(copy.deepcopy(result))

    def _store_completed(self, intent_id: str, result: Dict[str, Any]) -> None:
        if len(self._completed) >= self.max_intents and intent_id not in self._completed:
            # Bounded table: drop only the oldest *terminal* record, never a
            # pending intent (those live in _pending).
            oldest = next(iter(self._completed), None)
            if oldest is not None:
                self._completed.pop(oldest, None)
                self._intent_fp.pop(oldest, None)
                self._intent_scope.pop(oldest, None)
        self._completed[intent_id] = copy.deepcopy(result)

    def _drop_pending(self, conn: Any, all_sockets: bool = False) -> None:
        """Resolve only this socket's pending intents as local ``unknown``."""
        for intent_id, pending in list(self._pending.items()):
            if not all_sockets and pending.conn is not conn:
                continue
            self._pending.pop(intent_id, None)
            if pending.future.done():
                continue
            result = self._result_dict(
                intent_id,
                pending.session_id,
                pending.epoch,
                pending.attempt_id,
                "unknown",
                False,
                "socket closed before terminal result",
                {},
            )
            self._store_completed(intent_id, result)
            self._intent_scope[intent_id] = self._scope_for_pending(pending)
            pending.future.set_result(copy.deepcopy(result))

    def _result_dict(
        self,
        intent_id: str,
        session_id: Optional[str],
        epoch: Optional[str],
        attempt_id: Optional[str],
        status: str,
        ok: bool,
        detail: str,
        data: Dict[str, Any],
        world_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {
            "type": "command_result",
            "protocol": protocol.PROTOCOL_VERSION,
            "session_id": session_id,
            "world_epoch": epoch,
            "world_id": world_id,
            "intent_id": intent_id,
            "attempt_id": attempt_id,
            "status": status,
            "ok": bool(ok),
            "detail": detail,
            "data": copy.deepcopy(data),
        }

    # ------------------------------------------------------------------
    # World/epoch/session fencing
    # ------------------------------------------------------------------
    def _scope_for_session(self, session: Dict[str, Any]) -> Dict[str, str]:
        return {
            "world_id": str(session.get("world_id")),
            "world_epoch": str(session.get("epoch")),
            "session_id": str(session.get("session_id")),
            "principal_id": self.principal_id,
        }

    def _scope_for_pending(self, pending: _Pending) -> Dict[str, str]:
        return {
            "world_id": str(pending.world_id),
            "world_epoch": str(pending.epoch),
            "session_id": str(pending.session_id),
            "principal_id": self.principal_id,
        }

    def _completed_scope(
        self, intent_id: str, completed: Dict[str, Any]
    ) -> Dict[str, Optional[str]]:
        """Scope for a cached record.

        Records this listener settled carry an explicit scope.  A bare record
        injected through the test seam (no scope) is fenced by the fields it
        does carry; an unspecified field is not used to bypass fencing.
        """
        scope = self._intent_scope.get(intent_id)
        if scope is not None:
            return scope
        return {
            "world_id": completed.get("world_id"),
            "world_epoch": completed.get("world_epoch"),
            "session_id": completed.get("session_id"),
            "principal_id": self.principal_id,
        }

    def _scope_matches(
        self, scope: Dict[str, Optional[str]], session: Dict[str, Any]
    ) -> bool:
        expected = self._scope_for_session(session)
        for key in ("world_id", "world_epoch", "session_id", "principal_id"):
            actual = scope.get(key)
            if actual is None:
                continue
            if actual != expected[key]:
                return False
        return True

    def _pending_matches(
        self, pending: _Pending, session: Dict[str, Any]
    ) -> bool:
        return (
            pending.world_id == session.get("world_id")
            and pending.epoch == session.get("epoch")
            and pending.session_id == session.get("session_id")
        )

    # ------------------------------------------------------------------
    # Outbound command
    # ------------------------------------------------------------------
    async def notify_speech(self, frame: Dict[str, Any]) -> bool:
        """Push one validated speech frame to the active game, or drop it.

        One-way notification: no pending future, no ledger, no queue, no effect
        on command/result dispatch. Stale session/epoch and no-game are silent
        drops; a malformed frame is refused locally without closing the socket.
        """
        try:
            clean = protocol.validate_speech(frame)
            raw = json.dumps(clean, ensure_ascii=False, allow_nan=False)
            protocol.validate_frame_bytes(raw)
        except (ProtocolError, TypeError, ValueError) as exc:
            self.rejected_frames += 1
            self._logger.debug("dropping invalid speech frame: %s", getattr(exc, "code", "bad_speech"))
            return False
        session = self._active_session
        conn = self._active_conn
        if conn is None or session is None:
            return False
        if (clean["session_id"] != session["session_id"]
                or clean["world_epoch"] != session["epoch"]):
            return False
        try:
            await conn.send(raw)
        except ConnectionClosed:
            return False
        return True

    async def command(
        self,
        verb: str,
        args: Optional[Dict[str, Any]] = None,
        intent_id: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Send one logical intent and await its terminal result.

        * Same ``intent_id`` with the same fingerprint never replays.
        * Same ``intent_id`` with a changed fingerprint is a conflict.
        * Timeout returns local ``status=unknown`` and retains the intent.
        """
        args = {} if args is None else args
        try:
            fingerprint = protocol.fingerprint(verb, args)
        except ProtocolError as exc:
            return self._local_refusal(intent_id, "bad command: " + exc.code)

        if intent_id is None:
            intent_id = uuid.uuid4().hex
        if not protocol.is_identifier(intent_id):
            return self._local_refusal(None, "invalid intent_id")
        if timeout is None:
            timeout = self.command_timeout
        timeout = float(timeout)

        session = self._active_session
        conn = self._active_conn

        pending = self._pending.get(intent_id)
        if pending is not None:
            if session is None or not self._pending_matches(pending, session):
                return self._local_refusal(
                    intent_id, "intent belongs to another world/epoch/session"
                )
            if pending.fingerprint != fingerprint:
                return self._result_dict(
                    intent_id,
                    pending.session_id,
                    pending.epoch,
                    pending.attempt_id,
                    "refused",
                    False,
                    "intent fingerprint conflict",
                    {},
                    world_id=pending.world_id,
                )
            return await self._await_pending(pending, timeout)

        if session is not None:
            completed = self._completed.get(intent_id)
            if completed is not None:
                scope = self._completed_scope(intent_id, completed)
                if not self._scope_matches(scope, session):
                    # Stale authority from another world/epoch/session. Discard
                    # it so it can never be mistaken for this world's result.
                    self._completed.pop(intent_id, None)
                    self._intent_fp.pop(intent_id, None)
                    self._intent_scope.pop(intent_id, None)
                else:
                    if self._intent_fp.get(intent_id) != fingerprint:
                        return self._result_dict(
                            intent_id,
                            completed.get("session_id"),
                            completed.get("world_epoch"),
                            completed.get("attempt_id"),
                            "refused",
                            False,
                            "intent fingerprint conflict",
                            {},
                            world_id=completed.get("world_id"),
                        )
                    # Defensive copy: callers must not mutate cached authority.
                    return copy.deepcopy(completed)

        if conn is None or session is None:
            return self._local_refusal(intent_id, "no active game session")
        if len(self._pending) >= self.max_intents:
            return self._local_refusal(intent_id, "intent table full")

        attempt_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        pending = _Pending(
            intent_id=intent_id,
            fingerprint=fingerprint,
            attempt_id=attempt_id,
            conn=conn,
            session_id=session["session_id"],
            epoch=session["epoch"],
            world_id=session["world_id"],
            future=future,
        )
        self._pending[intent_id] = pending
        self._intent_fp[intent_id] = fingerprint
        self._intent_scope[intent_id] = self._scope_for_session(session)

        frame = {
            "type": "command",
            "protocol": protocol.PROTOCOL_VERSION,
            "session_id": session["session_id"],
            "world_epoch": session["epoch"],
            "intent_id": intent_id,
            "attempt_id": attempt_id,
            "verb": verb,
            "args": args,
        }
        try:
            raw = json.dumps(frame)
            protocol.validate_frame_bytes(raw)
            protocol.validate_command(json.loads(raw))
        except ProtocolError as exc:
            self._pending.pop(intent_id, None)
            self._intent_fp.pop(intent_id, None)
            self._intent_scope.pop(intent_id, None)
            return self._local_refusal(intent_id, "bad command: " + exc.code)
        try:
            await conn.send(raw)
        except ConnectionClosed:
            self._drop_pending(conn)
            return self._result_dict(
                intent_id,
                session["session_id"],
                session["epoch"],
                attempt_id,
                "unknown",
                False,
                "socket closed while sending command",
                {},
                world_id=session["world_id"],
            )
        return await self._await_pending(pending, timeout)

    async def _await_pending(self, pending: _Pending, timeout: float) -> Dict[str, Any]:
        try:
            result = await asyncio.wait_for(
                asyncio.shield(pending.future), timeout=timeout
            )
            # Each waiter gets its own copy, including concurrent waiters.
            return copy.deepcopy(result)
        except asyncio.TimeoutError:
            # Local unknown only; the intent is retained and never auto-replays.
            return self._result_dict(
                pending.intent_id,
                pending.session_id,
                pending.epoch,
                pending.attempt_id,
                "unknown",
                False,
                "timeout awaiting terminal result",
                {},
                world_id=pending.world_id,
            )

    def _local_refusal(self, intent_id: Optional[str], detail: str) -> Dict[str, Any]:
        return self._result_dict(
            intent_id, None, None, None, "refused", False, detail, {}
        )

    # ------------------------------------------------------------------
    # Utilities
    # ------------------------------------------------------------------
    async def _safe_close(self, conn, code: int, reason: str) -> None:
        try:
            await conn.close(code=code, reason=reason)
        except Exception:  # pragma: no cover - defensive
            pass

    async def wait_until_stopped(self) -> None:
        """Optional helper: block until ``stop`` has completed."""
        while self._server is not None:
            await asyncio.sleep(0.05)
