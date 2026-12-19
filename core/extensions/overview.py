"""What is installed and what it measures, for an extension that shows it (a dashboard).

Two read-only methods, each behind its own capability, so an extension that draws an
overview never needs the Core's HTTP API or the WebUI token:

``extensions.list`` (capability ``extensions.list``)
    every extension the runtime knows: its name, version, whether it is on and running,
    what it provides, and the prefix its statistics are recorded under;
``stats.snapshot`` (capability ``stats.read``)
    the statistics of the Core, optionally only the series that start with a prefix:
    counters (summed over the days asked), timing summaries and gauges.

Nothing here changes anything.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from core.extensions.gateway import ApiMethod, CallContext, Gateway, Param
from core.extensions.manifest import Manifest

CAP_LIST = "extensions.list"
CAP_STATS = "stats.read"

MAX_DAYS = 14
_PREFIX_RE = re.compile(r"[A-Za-z0-9_.:-]*")

#: ``StatsRegistry.snapshot``: ``(days) -> {today, days, timings, gauges, info}``.
SnapshotLoader = Callable[[int], dict[str, Any]]
#: What the runtime knows: ``(manifests, ids that are on, ids that are running)``.
ExtensionsLoader = Callable[[], tuple[Mapping[str, Manifest], set[str], set[str]]]


def provides_of(manifest: Manifest) -> list[str]:
    """A short, flat description of what ``manifest`` contributes (``interface:<id>``,
    ``engine:<kind>``, ``web``, ...), in a stable order."""
    p = manifest.provides
    found = [f"interface:{i.id}" for i in p.interfaces]
    found += [f"engine:{e}" for e in p.engines]
    found += [f"action:{a}" for a in p.actions]
    found += [f"hook:{h}" for h in p.hooks]
    found += [f"ui:{u.slot}" for u in p.ui]
    found += [f"protocol:{x.name}" for x in p.protocols]
    found += [f"vessel:{v.name}" for v in p.vessels]
    found += [f"skin:{s.name}" for s in p.skins]
    if p.web is not None:
        found.append("web")
    return found


def describe(manifest: Manifest, *, enabled: bool, running: bool) -> dict[str, Any]:
    from core.extensions.api import own_topic_prefix

    return {
        "id": manifest.id,
        "name": manifest.name or manifest.id,
        "version": manifest.version,
        "description": manifest.description,
        "kind": manifest.kind,
        "enabled": enabled,
        "running": running,
        "provides": provides_of(manifest),
        "stats_prefix": own_topic_prefix(manifest.id),
    }


def narrow(snapshot: dict[str, Any], prefix: str, days: int) -> dict[str, Any]:
    """The part of a registry snapshot an extension may read: series that start with
    ``prefix``, counters summed over ``days`` days (newest first)."""
    counters: dict[str, int] = {}
    per_day = snapshot.get("days") or {}
    for day in list(per_day)[:days]:
        for key, n in (per_day[day] or {}).items():
            if str(key).startswith(prefix):
                counters[key] = counters.get(key, 0) + int(n)
    timings = {
        k: v for k, v in (snapshot.get("timings") or {}).items() if k.startswith(prefix)
    }
    gauges = {
        k: v.get("value")
        for k, v in (snapshot.get("gauges") or {}).items()
        if k.startswith(prefix) and isinstance(v, dict)
    }
    return {
        "today": snapshot.get("today"),
        "days": days,
        "counters": counters,
        "timings": timings,
        "gauges": gauges,
    }


def register_overview_api(
    gateway: Gateway, extensions: ExtensionsLoader, snapshot: SnapshotLoader
) -> None:
    async def listing(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        manifests, enabled, running = extensions()
        rows = [
            describe(m, enabled=m.id in enabled, running=m.id in running)
            for _, m in sorted(manifests.items())
        ]
        return {"extensions": rows}

    async def stats_snapshot(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        return narrow(snapshot(args["days"]), args["prefix"], args["days"])

    gateway.register(
        ApiMethod(
            "extensions.list",
            CAP_LIST,
            (),
            listing,
            "Every extension: name, version, on/running, what it provides.",
        )
    )
    gateway.register(
        ApiMethod(
            "stats.snapshot",
            CAP_STATS,
            (
                Param(
                    "prefix",
                    required=False,
                    default="",
                    max_length=100,
                    pattern=_PREFIX_RE,
                ),
                Param(
                    "days",
                    "int",
                    required=False,
                    default=1,
                    minimum=1,
                    maximum=MAX_DAYS,
                ),
            ),
            stats_snapshot,
            "Read-only statistics, optionally only the series with a prefix.",
        )
    )
