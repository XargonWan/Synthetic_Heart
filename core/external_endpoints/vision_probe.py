"""Send one photo-sized image through the Iris path and report what came back.

Used by the WebUI's "Test Vision" button (one model) and by the bulk probe that
decides which models the Iris selector offers. It goes through
``ExternalIrisEngine`` exactly as a chat photo does: the same adapter code, the
Iris default prompt and the engine's own deadline.

A probe passes only when the answer contains the number written in the picture
(fresh every time, see ``core.vision_probe_image``). Any text is not enough: a
model that cannot see, or an endpoint that drops the image, still answers
("I can't see an image", "Media upload failed", an invented scene), and counting
that as a pass made blind models selectable. The check compares digits only, so it
holds in every language and never reads the wording of the answer.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
import tempfile
import time
from dataclasses import dataclass
from typing import Any

from core.vision_probe_image import build_probe_photo, new_probe_code

# A probe slower than this still passes but is flagged "slow": a chat photo is cut
# at 120 s, and an answer near that is a stall waiting to happen.
SLOW_MS = 30_000
_HANG_MARGIN_SECONDS = 10.0


@dataclass
class VisionProbeResult:
    """Outcome of one image probe of one model."""

    model: str
    ok: bool
    elapsed_ms: int
    image_bytes: int
    description: str = ""
    error: str = ""
    #: The model answered but did not read the number: it does not see the image.
    #: Unlike a timeout or an HTTP error (nothing was learnt), this is a verdict.
    blind: bool = False

    @property
    def slow(self) -> bool:
        return self.ok and self.elapsed_ms > SLOW_MS


def _iris_prompt() -> str:
    try:
        from plugins.iris_plugin.iris_plugin import _IRIS_DEFAULT_PROMPT_TEXT

        return str(_IRIS_DEFAULT_PROMPT_TEXT)
    except Exception:
        return "Describe this image."


_READ_NUMBER_REQUEST = (
    "Also read out the number written in the image, exactly as it appears."
)


def read_digits(text: str) -> str:
    """The ASCII digits of ``text`` in order; the probe compares numbers, not words."""
    return "".join(ch for ch in text or "" if ch in "0123456789")


def saw_code(description: str, code: str) -> bool:
    """True when ``description`` contains ``code`` (digits only, any wording around)."""
    return bool(code) and code in read_digits(description)


def effective_model(endpoint: Any, model: str | None) -> str:
    """The model a probe will test: the one asked for, else what a chat photo uses."""
    return (
        model
        or (endpoint.extra_config or {}).get("iris_model")
        or endpoint.default_model
        or ""
    )


async def run_vision_probe(
    endpoint: Any,
    adapter: Any,
    model: str | None,
    *,
    timeout_seconds: float | None = None,
) -> VisionProbeResult:
    """Probe ``model`` of ``endpoint`` with a photo; never raises.

    ``timeout_seconds`` replaces the engine's own deadline (the bulk probe uses a
    short one so a model that cannot answer images does not hold the run for two
    minutes). A model that was asked for explicitly is tested as such: the
    endpoint's ``iris_model`` would otherwise take precedence inside the engine.
    """
    from core.external_endpoints.bridges.iris_bridge import ExternalIrisEngine

    extra = dict(endpoint.extra_config or {})
    if model:
        extra.pop("iris_model", None)
    if timeout_seconds is not None:
        extra["timeout"] = timeout_seconds
    engine = ExternalIrisEngine(
        dataclasses.replace(endpoint, extra_config=extra), adapter
    )
    tested = effective_model(endpoint, model)
    code = new_probe_code()
    image = build_probe_photo(code)
    deadline = engine._get_request_timeout() + _HANG_MARGIN_SECONDS
    started = time.monotonic()
    path = ""
    result = None
    error = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            tmp.write(image)
            path = tmp.name
        result = await asyncio.wait_for(
            engine.describe_image(
                path,
                "image/jpeg",
                f"{_iris_prompt()}\n\n{_READ_NUMBER_REQUEST}",
                model=tested or None,
            ),
            timeout=deadline,
        )
    except asyncio.TimeoutError:
        result = None
    except Exception as exc:
        error = str(exc)
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
    elapsed_ms = int((time.monotonic() - started) * 1000)
    description = ((result.description if result else "") or "").strip()
    if description and saw_code(description, code):
        return VisionProbeResult(tested, True, elapsed_ms, len(image), description)
    if description:
        return VisionProbeResult(
            tested,
            False,
            elapsed_ms,
            len(image),
            description,
            error=(
                "The model answered but did not read the number written in the "
                "test picture: it does not receive or understand images."
            ),
            blind=True,
        )
    return VisionProbeResult(
        tested,
        False,
        elapsed_ms,
        len(image),
        error=error
        or (
            f"No description after {elapsed_ms / 1000:.0f}s for a "
            f"{len(image) // 1024} KB photo — timed out or the model/endpoint does "
            "not accept images (see the log)"
        ),
    )
