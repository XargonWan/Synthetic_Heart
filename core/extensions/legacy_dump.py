"""A snapshot of the old settings, for an extension that replaces an old plugin.

The Core does not know which extension replaces which old in-tree plugin, and it does not
migrate their data. It keeps one read-only copy of what was stored before (the ``config``
table and the keys of the ``.env`` file), and an extension that declares
``permissions.legacy`` (key prefixes) plus the capability ``legacy.read`` may read the keys
that start with one of its prefixes, once granted by the operator. What to do with them is the
extension's business, and so is remembering that it did (in its own storage).

The file is written once, at the first start that finds it missing, even a later one, never
rewritten afterwards, with mode ``0600`` (it holds tokens, like the ``config`` table).
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from core.extensions.gateway import ApiMethod, CallContext, Gateway

CAP_LEGACY = "legacy.read"
DUMP_NAME = "legacy_config.json"
DUMP_VERSION = 1

Reader = Callable[[], Awaitable[Mapping[str, str]]]


async def read_config_table() -> dict[str, str]:
    """Every stored ``config`` row."""
    from core.db import get_conn_ctx

    async with get_conn_ctx() as conn, conn.cursor() as cur:
        await cur.execute("SELECT config_key, value FROM config")
        rows = await cur.fetchall()
    found: dict[str, str] = {}
    for row in rows or []:
        key = row["config_key"] if isinstance(row, dict) else row[0]
        value = row["value"] if isinstance(row, dict) else row[1]
        if value is not None:
            found[str(key)] = str(value)
    return found


async def read_env_file() -> dict[str, str]:
    """The keys of the ``.env`` file and of the process environment (the file wins)."""
    try:
        from dotenv import dotenv_values
    except Exception:  # noqa: BLE001 - python-dotenv is optional
        return {}
    from core.app_paths import app_root

    found: dict[str, str] = {}
    try:
        path = app_root() / ".env"
        if path.is_file():
            for key, value in dotenv_values(path).items():
                if value is not None:
                    found[str(key)] = str(value)
    except Exception:  # noqa: BLE001 - an unreadable file is an empty one
        pass
    # In the container the ``.env`` file stays on the host: compose hands its keys over as
    # the process environment (``env_file``), so that is where the old settings live.
    for key, value in os.environ.items():
        found.setdefault(key, value)
    return found


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically and readable by the owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".legacy_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.chmod(tmp, 0o600)
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


async def ensure_legacy_dump(
    root: Path,
    read_config: Reader = read_config_table,
    read_env: Reader = read_env_file,
) -> bool:
    """Write the snapshot when it is missing. Returns whether it was written. Never raises."""
    path = root / DUMP_NAME
    try:
        if path.exists():
            return False
        config = dict(await read_config())
        env = dict(await read_env())
        if not config and not env:
            return False  # nothing to keep yet: try again at the next start
        _write_private(
            path,
            json.dumps(
                {
                    "version": DUMP_VERSION,
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "config": config,
                    "env": env,
                },
                ensure_ascii=False,
            ),
        )
        return True
    except Exception:  # noqa: BLE001 - never stop start-up; retried at the next start
        return False


def select(
    snapshot: Mapping[str, Any], prefixes: tuple[str, ...]
) -> dict[str, dict[str, str]]:
    """The keys of each part of the snapshot that start with one of ``prefixes``."""
    out: dict[str, dict[str, str]] = {"config": {}, "env": {}}
    for part in out:
        values = snapshot.get(part)
        if not isinstance(values, Mapping):
            continue
        out[part] = {
            str(k): str(v)
            for k, v in values.items()
            if isinstance(k, str) and isinstance(v, str) and k.startswith(prefixes)
        }
    return out


def register_legacy_api(gateway: Gateway, root: Path) -> None:
    """Register ``legacy.read``: the old settings the manifest asked for, nothing else."""

    async def read(ctx: CallContext, args: dict[str, Any]) -> dict[str, Any]:
        prefixes = ctx.manifest.permissions.legacy
        try:
            snapshot = json.loads((root / DUMP_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"available": False, "config": {}, "env": {}}
        if not isinstance(snapshot, dict):
            return {"available": False, "config": {}, "env": {}}
        return {"available": True, **select(snapshot, prefixes)}

    gateway.register(
        ApiMethod(
            CAP_LEGACY,
            CAP_LEGACY,
            (),
            read,
            "Read the old settings whose keys start with the prefixes the manifest "
            "declares (permissions.legacy): {available, config, env}. Read-only.",
        )
    )
