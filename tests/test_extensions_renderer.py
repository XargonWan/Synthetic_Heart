"""The avatar renderer slot: the manifest declaration, what the Core offers the chat page
and the route the page asks (``provides.renderer``, ``core/extensions/ui.py``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from core.extensions import ui, web
from core.extensions.api import register_core_api
from core.extensions.gateway import Gateway
from core.extensions.grants import MemoryGrantStore
from core.extensions.manifest import (
    Manifest,
    ManifestError,
    Permissions,
    Provides,
    RendererProvision,
    WebProvision,
    parse_manifest,
)
from core.extensions.memory_ports import memory_ports
from tests.test_extensions_gateway import Env


def _data(renderer: Any, web_table: Any = None) -> dict[str, Any]:
    provides: dict[str, Any] = {"renderer": renderer}
    if web_table is None:
        web_table = {"static": "web", "same_origin": True}
    if web_table is not False:
        provides["web"] = web_table
    return {
        "extension": {"id": "dev/rend", "name": "Rend", "version": "1.0"},
        "compat": {"core_api": ">=0.1"},
        "provides": provides,
    }


class TestManifest:
    def test_a_renderer_is_parsed(self) -> None:
        manifest = parse_manifest(
            _data({"format": "vrm", "module": "viewer.mjs"}), source="t"
        )
        assert manifest.provides.renderer == RendererProvision("vrm", "viewer.mjs")

    def test_no_renderer_is_none(self) -> None:
        data = _data({"format": "vrm", "module": "viewer.mjs"})
        del data["provides"]["renderer"]
        assert parse_manifest(data, source="t").provides.renderer is None

    @pytest.mark.parametrize(
        "bad",
        [
            {"format": "vrm"},
            {"module": "viewer.mjs"},
            {"format": "vrm", "module": "/viewer.mjs"},
            {"format": "vrm", "module": "../viewer.mjs"},
            {"format": "vrm", "module": "viewer.html"},
            {"format": "vrm", "module": "viewer.mjs", "extra": 1},
        ],
    )
    def test_a_bad_renderer_is_refused(self, bad: dict[str, Any]) -> None:
        with pytest.raises(ManifestError):
            parse_manifest(_data(bad), source="t")

    def test_a_renderer_needs_static_files(self) -> None:
        with pytest.raises(ManifestError) as info:
            parse_manifest(
                _data({"format": "vrm", "module": "viewer.mjs"}, web_table=False),
                source="t",
            )
        assert any("static" in e for e in info.value.errors)


def manifest(ext: str = "dev/rend", fmt: str = "vrm") -> Manifest:
    return Manifest(
        id=ext,
        name="rend",
        version="1.2.3",
        core_api=">=0.1",
        permissions=Permissions(
            capabilities=(web.CAP_STATIC, web.CAP_ORIGIN, ui.CAP_RENDERER)
        ),
        provides=Provides(
            web=WebProvision("web", same_origin=True),
            renderer=RendererProvision(fmt, "viewer.mjs"),
        ),
    )


@pytest_asyncio.fixture
async def env() -> AsyncIterator[Env]:
    ports, grants = memory_ports(), MemoryGrantStore()
    gateway = Gateway(grants=grants)
    register_core_api(gateway, ports)
    e = Env(gateway, grants, ports)
    try:
        yield e
    finally:
        await e.close()


ALL = (web.CAP_STATIC, web.CAP_ORIGIN, ui.CAP_RENDERER)


class TestOffer:
    @pytest.mark.asyncio
    async def test_no_extension_no_renderer(self, env: Env) -> None:
        assert ui.renderer(env.gateway) is None

    @pytest.mark.asyncio
    async def test_a_running_granted_renderer_is_offered_with_its_version(
        self, env: Env
    ) -> None:
        await env.connect(manifest(), grant=ALL)
        assert ui.renderer(env.gateway) == {
            "extension_id": "dev/rend",
            "format": "vrm",
            "module": "/x/dev/rend/viewer.mjs?v=1.2.3",
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("missing", ALL)
    async def test_it_runs_in_the_page_so_every_grant_is_needed(
        self, env: Env, missing: str
    ) -> None:
        await env.connect(manifest(), grant=tuple(c for c in ALL if c != missing))
        assert ui.renderer(env.gateway) is None

    @pytest.mark.asyncio
    async def test_the_first_one_by_id_wins(self, env: Env) -> None:
        await env.connect(manifest("dev/zz"), grant=ALL)
        await env.connect(manifest("dev/aa"), grant=ALL)
        found = ui.renderer(env.gateway)
        assert found is not None and found["extension_id"] == "dev/aa"


class TestRoute:
    @pytest.mark.asyncio
    async def test_the_page_asks_and_needs_the_token(
        self, env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import httpx
        from fastapi import FastAPI

        from core import webui_auth
        from core.extensions.webui_web import build_router

        monkeypatch.setattr(
            webui_auth,
            "request_authorized",
            lambda request: request.headers.get("x-ok") == "1",
        )
        app = FastAPI()
        app.include_router(build_router(env.gateway, lambda ext: tmp_path / ext))
        await env.connect(manifest(), grant=ALL)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as http:
            assert (await http.get("/api/extensions/renderer")).status_code == 401
            ok = await http.get("/api/extensions/renderer", headers={"x-ok": "1"})
        assert ok.json()["renderer"]["extension_id"] == "dev/rend"


def test_the_chat_page_loads_the_renderer_through_the_slot_not_a_core_file() -> None:
    home = Path("core/webui_templates/sections/home.html").read_text(encoding="utf-8")
    assert "/js/renderer_slot.js" in home and "vrm-viewer" not in home
    assert not Path("res/synth_webui/js/vrm-viewer.mjs").exists()


def test_the_renderer_capability_is_described_for_the_permissions_list() -> None:
    from core.extensions.webui_store import CAPABILITY_TEXT

    assert "chat page" in CAPABILITY_TEXT[ui.CAP_RENDERER]
