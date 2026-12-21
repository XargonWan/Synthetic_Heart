"""An interface an extension provides is listed with the icon of its package."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from core.core_initializer import INTERFACE_REGISTRY
from core.webui import SynthWebUIInterface


class _Iface:
    display_name = "Chat Thing"

    def __init__(self, extension_id: str | None) -> None:
        self._session = SimpleNamespace(extension_id=extension_id)

    def get_supported_actions(self) -> dict:
        return {}


def _listed(name: str) -> dict:
    client = TestClient(SynthWebUIInterface(autostart=False).app)
    rows = client.get("/api/components").json()["plugins"]
    return next(p for p in rows if p["name"] == name)


def test_an_extension_interface_shows_the_icon_of_its_package() -> None:
    INTERFACE_REGISTRY["icon_test_iface"] = _Iface("official/icon_test")
    try:
        row = _listed("icon_test_iface")
        assert row["icon_url"] == "/api/extensions/store/icon/official/icon_test"
        assert row["has_icon"] is True
        assert row["extension_id"] == "official/icon_test"
    finally:
        INTERFACE_REGISTRY.pop("icon_test_iface", None)


def test_a_built_in_interface_keeps_the_component_icon_route() -> None:
    INTERFACE_REGISTRY["icon_test_builtin"] = _Iface(None)
    try:
        row = _listed("icon_test_builtin")
        assert row["icon_url"] == "/api/plugins/icon_test_builtin/icon"
        assert row["extension_id"] is None
    finally:
        INTERFACE_REGISTRY.pop("icon_test_builtin", None)
