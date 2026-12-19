"""A photo-sized test image for the endpoint vision probe.

The probe must exercise what a chat photo exercises: a JPEG of 100-300 KB, not a
few-kilobyte PNG, so an endpoint that answers a thumbnail but stalls on a real
picture shows up. The scene is built deterministically (a fixed seed), so two
probes send comparable bytes and their timings can be compared.

The picture also carries a short number written large on a clean band. A model
that really receives the image can read it back; a model that cannot see (or an
endpoint that drops the image and answers anyway) cannot know it, because the
number is drawn fresh for every probe. That is what tells "answered" from "saw".
"""

from __future__ import annotations

import io
import random
import secrets

_WIDTH = 960
_HEIGHT = 720
_SEED = 20261120


CODE_DIGITS = 5
_BAND_HEIGHT = 190


def new_probe_code() -> str:
    """A fresh random number to write in the probe picture (digits only)."""
    return "".join(str(secrets.randbelow(10)) for _ in range(CODE_DIGITS))


def _code_font(size: int):  # noqa: ANN202 - PIL font type
    from PIL import ImageFont

    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1 has a fixed-size default font only
        return ImageFont.load_default()


def build_probe_photo(code: str | None = None) -> bytes:
    """Return a photo-like JPEG (sky, ground, many colourful shapes) with ``code`` on it."""
    from PIL import Image, ImageDraw

    rng = random.Random(_SEED)
    img = Image.new("RGB", (_WIDTH, _HEIGHT))
    draw = ImageDraw.Draw(img)
    horizon = _HEIGHT // 2
    for y in range(_HEIGHT):
        if y < horizon:
            shade = int(120 + 110 * y / horizon)
            colour = (shade // 2, shade // 1, 255)
        else:
            shade = int(150 - 90 * (y - horizon) / (_HEIGHT - horizon))
            colour = (shade // 2, shade, shade // 3)
        draw.line([(0, y), (_WIDTH, y)], fill=colour)
    for _ in range(900):
        x = rng.randrange(_WIDTH)
        y = rng.randrange(_HEIGHT)
        r = rng.randrange(4, 38)
        fill = (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        if rng.random() < 0.5:
            draw.ellipse([x - r, y - r, x + r, y + r], fill=fill)
        else:
            draw.rectangle([x - r, y - r // 2, x + r, y + r // 2], fill=fill)
    if code:
        # A plain light band at the bottom with the number in big black digits, so
        # reading it depends on seeing the image and not on the busy scene.
        top = _HEIGHT - _BAND_HEIGHT
        draw.rectangle([0, top, _WIDTH, _HEIGHT], fill=(248, 248, 248))
        font = _code_font(150)
        left, upper, right, lower = draw.textbbox((0, 0), code, font=font)
        x = (_WIDTH - (right - left)) // 2 - left
        y = top + (_BAND_HEIGHT - (lower - upper)) // 2 - upper
        draw.text((x, y), code, fill=(0, 0, 0), font=font)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()
