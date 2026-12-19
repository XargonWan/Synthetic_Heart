"""Context blocks an extension adds to the prompt (see :mod:`core.extensions.actions`).

``core.prompt_engine`` renders the plugin blocks it knows (``_PLUGIN_CONTEXT_BLOCKS``) and warns
about an injected key nobody renders. An extension that wants a block in every prompt (the weather,
what the house is doing) cannot be in that table, so it registers here: a key, which is always
``ext_<extension>_<name>`` and so never collides with a built-in one, and the heading the block is
drawn under. The prompt engine reads :func:`all_blocks`.
"""

from __future__ import annotations

import re

_HEADING = re.compile(r"^[^\[\]\x00-\x1f]{1,40}$")
#: The built-in provider keys a block may replace (``supersedes``): when the block is present
#: and not blank, the provider's own text for the same thing is dropped, so the model is
#: never told two stories about the weather or the place.
SUPERSEDABLE = ("weather", "location")
_BLOCKS: dict[str, tuple[str, str | None]] = {}


def clean_heading(text: str) -> str | None:
    """``[Heading]`` for a title, or ``None`` when the title is not acceptable."""
    title = text.strip()
    return f"[{title}]" if _HEADING.match(title) else None


def register(key: str, heading: str, supersedes: str | None = None) -> None:
    _BLOCKS[key] = (heading, supersedes if supersedes in SUPERSEDABLE else None)


def unregister(key: str) -> None:
    _BLOCKS.pop(key, None)


def keys() -> frozenset[str]:
    return frozenset(_BLOCKS)


def all_blocks() -> tuple[tuple[str, str, str | None], ...]:
    """The registered blocks in the shape of ``_PLUGIN_CONTEXT_BLOCKS``:
    ``(key, heading, supersedes)``."""
    return tuple(
        (key, heading, supersedes)
        for key, (heading, supersedes) in sorted(_BLOCKS.items())
    )
