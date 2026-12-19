"""The old weather plugin's scheduled report is removed at startup: nothing delivers it any more."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import pytest

import core.migrations as migrations


class _Cursor:
    def __init__(self, log: list[tuple[str, tuple[Any, ...]]], rows: int) -> None:
        self.log, self.rowcount = log, rows

    async def execute(self, sql: str, params: Any = None) -> None:
        self.log.append((" ".join(str(sql).split()), tuple(params or ())))

    async def __aenter__(self) -> "_Cursor":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


class _Conn:
    def __init__(self, log: list[tuple[str, tuple[Any, ...]]], rows: int) -> None:
        self.log, self.rows, self.commits = log, rows, 0

    def cursor(self) -> _Cursor:
        return _Cursor(self.log, self.rows)

    async def commit(self) -> None:
        self.commits += 1


def _db(
    monkeypatch: pytest.MonkeyPatch, rows: int, table: bool = True
) -> tuple[list[Any], _Conn]:
    import core.db as core_db

    log: list[tuple[str, tuple[Any, ...]]] = []
    conn = _Conn(log, rows)

    @asynccontextmanager
    async def ctx():
        yield conn

    async def exists(cur: Any, name: str, db_type: str) -> bool:
        return table

    monkeypatch.setattr(core_db, "get_conn_ctx", ctx)
    monkeypatch.setattr(migrations, "_table_exists", exists)
    return log, conn


@pytest.mark.asyncio
async def test_only_the_weather_plugins_events_are_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log, conn = _db(monkeypatch, rows=2)
    await migrations._migrate_weather_events()  # noqa: SLF001
    [(sql, params)] = log
    assert sql == "DELETE FROM scheduled_events WHERE created_by = %s"
    assert params == ("weather_plugin",)
    assert conn.commits == 1


@pytest.mark.asyncio
async def test_nothing_is_committed_when_there_was_nothing_to_delete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, conn = _db(monkeypatch, rows=0)
    await migrations._migrate_weather_events()  # noqa: SLF001
    assert conn.commits == 0


@pytest.mark.asyncio
async def test_a_database_without_the_table_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log, conn = _db(monkeypatch, rows=3, table=False)
    await migrations._migrate_weather_events()  # noqa: SLF001
    assert log == [] and conn.commits == 0


def test_it_is_registered() -> None:
    assert "migrate_weather_events" in dict(migrations._STARTUP_MIGRATIONS)  # noqa: SLF001
