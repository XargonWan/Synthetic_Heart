from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_access(tmp_path):
    from core.library_api import install

    app = FastAPI()
    seen = []

    def auth(request):
        return request.headers.get("authorization") == "Bearer example"

    def handle(payload):
        seen.append(payload)
        return {"hits": []}

    install(app, tmp_path / "test.db", auth, handle)
    c = TestClient(app, base_url="https://server")
    h = {
        "origin": "https://server",
        "x-synth-library": "1",
        "authorization": "Bearer example",
    }

    def post(**extra):
        return c.post(
            "/api/library/chat",
            headers={**h, **extra},
            json={"op": "search", "chat": False, "query": "west", "mode": "fast"},
        )

    assert post(origin="https://other").status_code == 403
    assert post(authorization="").status_code == 403
    assert not seen
    assert post().status_code == 200 and seen[-1]["chat"] is True
    assert (
        c.post("/api/library/chat", headers=h, json={"op": "remove"}).status_code == 400
    )
    assert len(seen) == 1
