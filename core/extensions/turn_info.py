"""A JSON-safe snapshot of the turn, handed to extension hooks.

Extensions run in their own processes, so every hook that needs to know who is
talking (prompt blocks, dynamic recon questions, action calls, debrief) gets the
same structural snapshot instead of Core message objects.  Nothing here reads
message text to decide a flag: routing, beat and owner checks come from the same
helpers the Core uses (``beat_info``, ``resolve_chat_kind``,
``is_verified_private_owner_turn``, ``is_vessel_turn``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_MAX_TEXT = 4000

#: Routing/context flags that mark a turn as internal work rather than a person
#: talking to the synth.  Mirrors the flags the old prompt hooks relied on when
#: they ran in-process.
_INTERNAL_FLAGS = (
    "is_grillo_internal",
    "is_grillo_beat",
    "grillo_beat",
    "from_debrief",
    "is_system",
    "internal",
    "system_message",
    "drone",
)


def session_reads_text(session: Any) -> bool:
    """Check both the extension's opt-in and the operator's live grant per hook."""
    manifest = getattr(session, "manifest", None)
    permissions = getattr(manifest, "permissions", None)
    return bool(
        getattr(permissions, "reads_text", False) and session.allowed("turn.read_text")
    )


def turn_snapshot(
    message: Any, context_memory: Any = None, *, include_text: bool = True
) -> dict[str, Any]:
    """Return the snapshot shared by ``prompt.contribute``, ``recon.instruction``,
    ``action.execute`` and ``debrief.contribute``.

    ``include_text=False`` leaves ``text`` empty so a hook can receive routing metadata
    without the person's message; only extensions whose manifest sets
    ``permissions.reads_text`` get the text.
    """
    ctx = context_memory if isinstance(context_memory, Mapping) else {}
    path = getattr(message, "interface_path", None) or ctx.get("interface_path") or ""
    path = str(path) if isinstance(path, str) else ""
    interface = str(ctx.get("interface") or "")
    if not interface and path:
        interface = path.split("/", 1)[0]
    interface = interface[:40]

    beat = bool(ctx.get("grillo_beat")) or bool(getattr(message, "grillo_beat", False))
    beat_type = str(ctx.get("beat_type") or getattr(message, "beat_type", "") or "")

    sender = getattr(message, "from_user", None) or getattr(message, "user", None)
    raw_id = getattr(sender, "id", None)
    sender_id = "" if raw_id in (None, 0, "0") else str(raw_id)[:64]
    sender_is_bot = bool(getattr(sender, "is_bot", False))

    chat_type = str(getattr(getattr(message, "chat", None), "type", None) or "")
    if not chat_type:
        chat_type = str(ctx.get("chat_type") or "")
    chat_kind: str | None = None
    try:
        from core.chat_context import resolve_chat_kind

        chat_kind = resolve_chat_kind(message, path or None)
    except Exception:
        chat_kind = None
    if chat_kind is None and chat_type:
        kind = chat_type.strip().lower()
        if kind in {"private", "dm"}:
            chat_kind = "dm"
        elif kind in {"group", "supergroup", "channel"}:
            chat_kind = "group"

    internal = any(bool(ctx.get(key)) for key in _INTERNAL_FLAGS)
    system = bool(
        internal
        or getattr(message, "is_synthetic", False)
        or getattr(message, "is_system", False)
    )

    vessel = False
    if path:
        try:
            from core.vessel_focus import is_vessel_turn

            vessel = bool(is_vessel_turn(message, dict(ctx), path))
        except Exception:
            vessel = False

    owner = False
    try:
        from core.chat_context import is_verified_private_owner_turn

        owner = bool(
            is_verified_private_owner_turn(
                message, interface or None, path or None, dict(ctx)
            )
        )
    except Exception:
        owner = False

    text = getattr(message, "text", None)
    if not isinstance(text, str):
        text = "" if text is None else str(text)

    return {
        "interface_path": path[:200],
        "interface": interface,
        "text": text[:_MAX_TEXT] if include_text else "",
        "sender_id": sender_id,
        "sender_is_bot": sender_is_bot,
        "chat_kind": chat_kind,
        "chat_type": chat_type[:20],
        "beat": beat,
        "beat_type": beat_type[:60],
        "internal": internal,
        "system": system,
        "vessel": vessel,
        "owner": owner,
    }
