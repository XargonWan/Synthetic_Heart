"""Same-origin operator library. No chat pipeline, plugins or prompt delivery."""

import asyncio
import json
from pathlib import Path
from fastapi import Request, HTTPException
from starlette.responses import JSONResponse


def authorized(request):
    from core import webui_auth

    token = webui_auth.configured_token()
    if token:
        return bool(webui_auth.credential_kind(dict(request.headers), {}, token))
    return (
        request.client is not None
        and request.client.host in ("127.0.0.1", "::1")
        and request.url.hostname in ("localhost", "127.0.0.1", "::1")
        and not any(
            h.startswith(("forwarded", "x-forwarded", "x-real-ip"))
            for h in request.headers
        )
    )


def install(app, path=None, check=authorized, handle=None):
    lock = asyncio.Lock()
    if handle is None:
        from .library_store import Library

        db = path or Path(__file__).resolve().parents[1] / "data" / "library.sqlite"

        def handle(payload):
            db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            return Library(db).run(payload)

    async def dispatch(request, chat):
        headers = request.headers
        if (
            headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
            or headers.get("x-synth-library") != "1"
            or not check(request)
        ):
            raise HTTPException(403, "Use a signed-in WebUI or direct localhost.")
        if headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415)
        data = bytearray()
        async for block in request.stream():
            if len(data) + len(block) > 12 * 1024 * 1024:
                raise HTTPException(413, "Split this batch.")
            data.extend(block)
        try:
            payload = json.loads(data)
            if not isinstance(payload, dict):
                raise ValueError
            if chat and payload.get("op") != "search":
                raise ValueError
            if payload.get("op") == "search":
                payload["chat"] = chat
            async with lock:
                result = await asyncio.to_thread(handle, payload)
                if not check(request):
                    raise HTTPException(403)
                return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (ValueError, TypeError, KeyError, RecursionError):
            raise HTTPException(
                400, "Check input or refresh the library before retrying."
            ) from None
        except RuntimeError:
            raise HTTPException(
                503, "Mode unavailable. Check local models or use Fast."
            ) from None

    @app.post("/api/library")
    async def manage(request: Request):
        return await dispatch(request, False)

    @app.post("/api/library/chat")
    async def lookup(request: Request):
        return await dispatch(request, True)
