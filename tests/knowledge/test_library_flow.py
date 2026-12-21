from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.library_api import install


def test_flow(tmp_path):
    app = FastAPI()
    install(app, tmp_path / "tmp.sqlite", lambda _: True)
    c = TestClient(
        app,
        base_url="https://localhost",
        headers={"origin": "https://localhost", "X-Synth-Library": "1"},
    )

    def call(op, chatpath=False, **kw):
        r = c.post(
            "/api/library" + ("/chat" if chatpath else ""), json=dict(op=op, **kw)
        )
        assert r.status_code == 200, r.text
        return r.json()

    def hits(mode="fast"):
        return call("search", True, query="bronze", mode=mode)["hits"]

    name = "keep.md"
    d = call(
        "save",
        docs=[dict(name=name, text="The bronze key opens the gate.", revision=None)],
    )["docs"][0]
    assert not hits()
    d = call("grant", name=name, revision=d["revision"], chat=True)["docs"][0]
    assert hits()[0]["name"] == name
    if __import__("os").getenv("LIBRARY_TEST_MODELS") == "1":
        for mode in ("deep", "multi"):
            assert (
                call("search", True, query="The bronze key opens the gate.", mode=mode)[
                    "hits"
                ][0]["name"]
                == name
            )
    d = call(
        "save", docs=[dict(name=name, text="A bronze statue.", revision=d["revision"])]
    )["docs"][0]
    assert not hits()
    d = call("undo", name=name, revision=d["revision"])["docs"][0]
    assert not hits()
    assert not call("remove", name=name, revision=d["revision"])["docs"]
    assert not hits()
