import asyncio
from core.library_store import Library


def test_auto(tmp_path):
    from core.library_context import references

    path = tmp_path / "library.sqlite"
    db = Library(path)
    name = "tower.md"

    def ref(origin="synth_webui", q="Where is the bronze key?"):
        return asyncio.run(references(q, origin, "synth_webui/user", path))

    assert not ref() and not path.exists()
    doc = db.run(
        dict(
            op="save",
            docs=[
                dict(
                    name=name,
                    text="West tower: bronze key inside a vase.",
                    revision=None,
                )
            ],
        )
    )["docs"][0]

    def grant(**kw):
        return db.run(dict(op="grant", name=name, revision=doc["revision"], **kw))

    grant(chat=True)
    assert not ref()
    grant(automatic=True)
    assert "vase" in ref() and name in ref()
    assert not ref("telegram_bot") and not ref(q="hello")

    def external(route):
        return asyncio.run(references("bronze key", route.split("/")[0], route, path))

    assert not external("telegram_bot/12")
    grant(automatic=True, all_interfaces=True)
    for route in [
        "telegram_bot/12/34",
        "discord_bot/52",
        "matrix_chat/!room:example.org",
        "fluxer_bot/123",
        "custom_chat/42",
    ]:
        assert "vase" in external(route)
    assert not external("grillo/-1")
    grant(automatic=False)
    assert not external("discord_bot/52")
    assert not ref()
    grant(automatic=True)
    db.run(
        dict(
            op="save",
            docs=[dict(name=name, text="bronze key moved", revision=doc["revision"])],
        )
    )
    assert not ref()
