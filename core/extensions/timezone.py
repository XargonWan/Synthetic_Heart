"""The house's time zone, from an extension that knows it (capability ``time.house_zone``).

The Core's clock follows the ``TZ`` setting. An extension that talks to the home itself (a
home-automation hub) learns the zone the household really lives in and may say so with
``timezone.set``: the Core's clock follows it, with ``TZ`` as the fallback. ``timezone.set`` with an
empty ``zone`` gives the clock back. An unknown zone is refused (the clock never moves on a bad
name). The last extension to set it wins; a session that ends gives the clock back only if the
zone is still the one it set.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from synth_sdk.rpc import ErrorCode, RpcError

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param, Session

CAP_ZONE = "time.house_zone"
_ZONE_RE = re.compile(r"[A-Za-z0-9_+./-]*")


class TimezonePort(Protocol):
    def valid(self, zone: str) -> bool: ...

    def get(self) -> str: ...

    def set(self, zone: str) -> str: ...


def register_timezone_api(gateway: Gateway, port: TimezonePort) -> None:
    def slot(session: Session) -> dict[str, Any]:
        return session.state.setdefault("timezone", {"zone": ""})

    def on_attach(session: Session) -> None:
        async def cleanup() -> None:
            mine = slot(session)["zone"]
            if mine and port.get() == mine:
                port.set("")
            slot(session)["zone"] = ""

        session.on_close(cleanup)

    gateway.on_attach.append(on_attach)

    async def set_zone(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        zone = args["zone"].strip()
        if zone and not port.valid(zone):
            raise RpcError(ErrorCode.INVALID_PARAMS, f"{zone!r} is not a time zone")
        slot(ctx.session)["zone"] = zone
        return {"zone": port.set(zone)}

    gateway.register(
        ApiMethod(
            "timezone.set",
            CAP_ZONE,
            (Param("zone", max_length=64, pattern=_ZONE_RE),),
            set_zone,
            "Tell the Core the time zone of the house (empty: give the clock back).",
        )
    )


class CoreTimezone:
    """``TimezonePort`` backed by ``core.time_zone_utils``."""

    def valid(self, zone: str) -> bool:
        from zoneinfo import ZoneInfo

        try:
            ZoneInfo(zone)
        except Exception:  # noqa: BLE001 - any failure is "not a zone"
            return False
        return True

    def get(self) -> str:
        from core.time_zone_utils import get_house_timezone

        return get_house_timezone()

    def set(self, zone: str) -> str:
        from core.time_zone_utils import set_house_timezone

        return set_house_timezone(zone)
