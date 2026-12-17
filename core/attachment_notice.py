"""What the synth is told when a file somebody sent never reached it.

Any attachment is a media. When one does not arrive (too large for the interface to
download, a failed transfer, a format nothing can open), the synth must know, whichever
interface the message came from: otherwise it answers about a file it never saw as if it
had read it, and then insists it did when asked.

An interface reports *what* happened as structured data (a filename and a reason from
:data:`REASONS`); the wording lives here, once, so every interface says the same thing.
The note is static English framing around the filename, like the description block Iris
adds for an image: nothing in it depends on the language or the content of the message.
"""

from __future__ import annotations

from typing import Any

#: Why a file did not arrive. An interface picks one; the Core words it.
REASONS: dict[str, str] = {
    "too_large": "it is too large to be downloaded",
    "download_failed": "the download failed",
    "unsupported": "its format cannot be opened",
    "not_handled": "this chat interface does not hand files over to you",
}

DEFAULT_REASON = "download_failed"
MAX_ITEMS = 20
MAX_NAME = 200


def normalise(items: Any) -> list[dict[str, Any]]:
    """Check what an interface reported. Raises :class:`ValueError` on a bad shape."""
    if items is None:
        return []
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError("unreceived must be a list of objects")
    if len(items) > MAX_ITEMS:
        raise ValueError(f"at most {MAX_ITEMS} unreceived attachments per message")
    out: list[dict[str, Any]] = []
    for item in items:
        name = item.get("filename")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("an unreceived attachment needs a filename")
        reason = item.get("reason", DEFAULT_REASON)
        if reason not in REASONS:
            raise ValueError(f"unknown reason {reason!r}; use one of {sorted(REASONS)}")
        size = item.get("size")
        out.append(
            {
                "filename": name.strip()[:MAX_NAME],
                "reason": reason,
                "size": size if isinstance(size, int) and size >= 0 else None,
            }
        )
    return out


def unreceived_note(items: list[dict[str, Any]]) -> str:
    """The block appended to the message: one line per file that did not arrive."""
    lines = []
    for item in items:
        why = REASONS[item["reason"]]
        size = item.get("size")
        where = f" ({size / 1048576:.1f} MB)" if size else ""
        lines.append(
            f'[Attachment "{item["filename"]}"{where} was sent to you but you did not '
            f"receive it: {why}. You cannot see its content, so do not answer as if "
            "you had read it.]"
        )
    return "\n".join(lines)
