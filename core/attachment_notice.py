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
    "too_large": "it is larger than the media storage you are allowed",
    "platform_limit": "the chat platform does not let it be downloaded (its own size limit)",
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


def _quota_mb() -> int | None:
    try:
        from core.extensions.runtime import media_storage_quota_bytes

        return media_storage_quota_bytes() // 1048576
    except Exception:  # noqa: BLE001 - the note must never fail the message
        return None


def unreceived_note(items: list[dict[str, Any]]) -> str:
    """The block appended to the message: one line per file that did not arrive."""
    lines = []
    for item in items:
        why = REASONS[item["reason"]]
        size = item.get("size")
        where = f" ({size / 1048576:.1f} MB)" if size else ""
        line = (
            f'[Attachment "{item["filename"]}"{where} was sent to you but you did not '
            f"receive it: {why}. You cannot see its content, so do not answer as if "
            "you had read it."
        )
        if item["reason"] == "too_large":
            quota = _quota_mb()
            if quota == 0:
                line += (
                    " The media storage is set to 0, so no file is accepted: tell the "
                    "person, who can raise it in the settings (Media storage, "
                    "MEDIA_STORAGE_QUOTA_MB)."
                )
            else:
                limit = f"{quota} MB" if quota else "the current limit"
                line += (
                    f" The media storage is {limit}: tell the person the file was too "
                    "big and that they can raise it in the settings (Media storage, "
                    "MEDIA_STORAGE_QUOTA_MB)."
                )
        lines.append(line + "]")
    return "\n".join(lines)


def _size_text(size: Any) -> str:
    if not isinstance(size, int) or size < 0:
        return ""
    if size >= 1048576:
        return f"{size / 1048576:.1f} MB"
    return f"{max(1, round(size / 1024))} KB"


def received_note(items: list[dict[str, Any]]) -> str:
    """One line per file that arrived but that the Core cannot show the model inline.

    The other half of :func:`unreceived_note`: a file the synth *has* but cannot see (a
    document of a kind no engine takes as input) must still be announced, with where it
    is, or the synth never learns it came with the message and answers as if there was
    none. The Core names no action: the model picks one of those it was given that can open
    a file, and passes the path.

    This note is the **fallback**, not the intended way to read a file. A plugin that reads
    a kind of file should not be reached by editing this text or by naming it here: see
    ``docs/plugin_platform/media_intake_design.rst`` (the Core calls the action the plugin
    declared for that MIME type, before the turn; this note is used when none did).
    """
    lines = []
    for item in items:
        facts = ", ".join(
            part
            for part in (str(item.get("mime_type") or ""), _size_text(item.get("size")))
            if part
        )
        where = f" ({facts})" if facts else ""
        lines.append(
            f'[Attachment "{item["filename"]}"{where} was received and saved at '
            f"{item['path']}. It is not shown to you directly: read it yourself with an "
            "action that opens documents, one part at a time, passing this path exactly as "
            "written (copy it, do not retype it). "
            "If it is long, tell the person before you start.]"
        )
    return "\n".join(lines)
