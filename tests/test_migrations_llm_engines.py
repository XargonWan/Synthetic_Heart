"""The legacy LLM engines become endpoints with the engine's own name, once."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from core import migrations_llm_engines as mig
from core.migrations_llm_engines import dropped_routes, plan_endpoints


def by_name(values: dict[str, str]) -> dict[str, mig.EndpointPlan]:
    return {p.name: p for p in plan_endpoints(values)}


def test_an_engine_without_a_key_is_not_migrated() -> None:
    assert plan_endpoints({}) == []
    assert plan_endpoints({"OPENROUTER_DEFAULT_MODEL": "x/y"}) == []


def test_each_configured_engine_keeps_its_name_and_takes_its_options() -> None:
    plans = by_name(
        {
            "ANTHROPIC_API_KEY": "a-key",
            "ANTHROPIC_MAX_TOKENS": "2048",
            "GEMINI_API_KEY": "g-key",
            "GEMINI_MODEL": "gemini-3-flash",
            "GEMINI_SEARCH_GROUNDING": "true",
            "OPENROUTER_API_KEY": "o-key",
            "OPENROUTER_DISABLE_TOOLS": "1",
            "OPENROUTER_APP_NAME": "Mine",
            "XAI_API_KEY": "x-key",
        }
    )
    assert set(plans) == {"anthropic", "gemini_api", "openrouter", "xai_grok"}
    assert plans["anthropic"].protocol == "anthropic"
    assert plans["anthropic"].extra_config == {"max_tokens": 2048}
    gem = plans["gemini_api"]
    assert gem.protocol == "gemini" and gem.default_model == "gemini-3-flash"
    assert gem.extra_config == {"search_grounding": True}
    assert gem.subsystem_map == {"cortex": True, "auris": True}
    router = plans["openrouter"]
    assert router.base_url == "https://openrouter.ai/api/v1"
    assert router.extra_config == {
        "disable_tools": True,
        "headers": {"X-Title": "Mine"},
    }
    assert plans["xai_grok"].base_url == "https://api.x.ai/v1"


def test_openapi_needs_an_address_not_a_key_and_keeps_its_switches() -> None:
    assert "openapi" not in by_name({"OPENAPI_API_KEY": "k"})
    plan = by_name(
        {
            "OPENAPI_BASE_URL": "http://localhost:8080/v1",
            "OPENAPI_TIMEOUT": "120",
            "OPENAPI_MAX_RETRIES": "5",
            "OPENAPI_CUSTOM_HEADERS": '{"X-Org": "7"}',
            "OPENAPI_SUPPORTS_TOOLS": "false",
        }
    )["openapi"]
    assert plan.api_key == "" and plan.base_url == "http://localhost:8080/v1"
    assert plan.extra_config == {
        "timeout": 120.0,
        "retry_attempts": 5,
        "headers": {"X-Org": "7"},
        "disable_tools": True,
    }


def test_garbage_options_are_ignored_not_fatal() -> None:
    plan = by_name(
        {
            "OPENAPI_BASE_URL": "http://h",
            "OPENAPI_TIMEOUT": "soon",
            "OPENAPI_CUSTOM_HEADERS": "[not json",
            "XAI_API_KEY": "k",
            "XAI_MAX_TOKENS": "-3",
        }
    )
    assert plan["openapi"].extra_config == {}
    assert plan["xai_grok"].extra_config == {}


def test_model_routes_are_reported_when_set() -> None:
    assert not dropped_routes({"OPENROUTER_MODEL_ROUTES": "{}"})
    assert not dropped_routes({})
    assert dropped_routes({"OPENROUTER_MODEL_ROUTES": '{"scopes": {"a": "b"}}'})


class FakeDb:
    def __init__(self, config: dict[str, str]) -> None:
        self.config = dict(config)
        self.statements: list[str] = []
        self.models: dict[int, str] = {}

    @asynccontextmanager
    async def ctx(self):  # noqa: ANN202
        db = self

        class Cursor:
            rows: list[Any] = []

            async def execute(self, sql: str, params: Any = ()) -> None:
                sql = " ".join(sql.split())
                db.statements.append(sql)
                params = tuple(params or ())
                if sql.startswith("SELECT config_key"):
                    wanted = set(params)
                    self.rows = [(k, v) for k, v in db.config.items() if k in wanted]
                elif sql.startswith("INSERT INTO config"):
                    db.config[params[0]] = params[1]
                elif sql.startswith("DELETE FROM config"):
                    db.config.pop(params[0], None)
                elif sql.startswith("UPDATE external_endpoints"):
                    db.models[params[1]] = params[0]

            async def fetchall(self) -> list[Any]:
                return self.rows

            async def __aenter__(self) -> "Cursor":
                return self

            async def __aexit__(self, *a: Any) -> bool:
                return False

        class Conn:
            def cursor(self) -> Cursor:
                return Cursor()

            async def commit(self) -> None:
                return None

        yield Conn()


class FakeRegistry:
    def __init__(self, existing: tuple[str, ...] = ()) -> None:
        self.added: dict[str, Any] = {}
        self.existing = set(existing)

    async def get_endpoint_by_name(self, name: str) -> Any:
        return SimpleNamespace(id=1) if name in self.existing else None

    async def add_endpoint(self, name: str, *args: Any) -> Any:
        self.added[name] = args
        return SimpleNamespace(id=len(self.added) + 10)


def run_setup(monkeypatch: pytest.MonkeyPatch, config: dict[str, str], reg: Any):
    import core.db as core_db
    import core.external_endpoints.registry as endpoints

    db = FakeDb(config)
    monkeypatch.setattr(core_db, "get_conn_ctx", db.ctx)
    monkeypatch.setattr(endpoints, "get_external_endpoint_registry", lambda: reg)
    for key in mig.KEYS:
        monkeypatch.delenv(key, raising=False)
    return db


@pytest.mark.asyncio
async def test_the_migration_creates_the_endpoint_once_and_marks_it_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = FakeRegistry()
    db = run_setup(
        monkeypatch,
        {"OPENROUTER_API_KEY": "k", "OPENROUTER_DEFAULT_MODEL": "x/y"},
        reg,
    )
    await mig.migrate_legacy_llm_engines()
    assert list(reg.added) == ["openrouter"]
    base, protocol, key = reg.added["openrouter"][:3]
    assert (base, protocol, key) == ("https://openrouter.ai/api/v1", "openai", "k")
    assert db.models == {11: "x/y"}  # the model, written directly
    assert db.config[mig.MARKER] == "1"
    # a second start does nothing, even though the operator deleted the endpoint since
    reg.added.clear()
    await mig.migrate_legacy_llm_engines()
    assert reg.added == {}


@pytest.mark.asyncio
async def test_an_endpoint_that_already_has_the_name_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = FakeRegistry(existing=("anthropic",))
    db = run_setup(monkeypatch, {"ANTHROPIC_API_KEY": "k", "XAI_API_KEY": "x"}, reg)
    await mig.migrate_legacy_llm_engines()
    assert list(reg.added) == ["xai_grok"]
    assert db.config[mig.MARKER] == "1"


@pytest.mark.asyncio
async def test_the_environment_wins_over_the_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reg = FakeRegistry()
    run_setup(monkeypatch, {"XAI_API_KEY": "from-table"}, reg)
    monkeypatch.setenv("XAI_API_KEY", "from-env")
    await mig.migrate_legacy_llm_engines()
    assert reg.added["xai_grok"][2] == "from-env"
