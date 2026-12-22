"""Interface-agnostic facts about the chat a message arrived in.

Interfaces hand the core raw data on the message (``message.chat.type``,
``message.chat.title``, ``message.from_user``); the core decides what the model
is told. Nothing here knows a platform: it normalises what the message carries.
"""

from __future__ import annotations

from typing import Any

DM = "dm"
GROUP = "group"

_DM_TYPES = frozenset({"private", "dm", "direct"})
_GROUP_TYPES = frozenset({"group", "supergroup", "channel"})


def resolve_chat_kind(message: Any, interface_path: str | None = None) -> str | None:
    """Return ``"dm"`` or ``"group"`` for the chat of ``message``, or ``None``.

    The interface-provided ``message.chat.type`` wins (``private`` is a DM;
    ``group``, ``supergroup`` and ``channel`` are groups). When the message does
    not carry one, fall back to what the interface declared about its paths
    (``core.interface_traits``: some interfaces use a negative chat id for groups).
    """
    raw = getattr(getattr(message, "chat", None), "type", None)
    if isinstance(raw, str):
        kind = raw.strip().lower()
        if kind in _DM_TYPES:
            return DM
        if kind in _GROUP_TYPES:
            return GROUP
    if interface_path:
        try:
            from core.interface_traits import chat_kind_for_path

            return chat_kind_for_path(str(interface_path))
        except Exception:
            return None
    return None


def sender_is_trainer(message: Any, interface_name: str | None) -> bool | None:
    """Whether the sender of ``message`` is the trainer of ``interface_name``.

    ``None`` means "cannot tell": no sender, no interface, or no trainer
    configured for that interface. Callers must treat ``None`` as unknown and
    never as "not the trainer", so a deployment without a trainer id keeps its
    behaviour. Same comparison the message queue uses to pick the trainer cortex.
    """
    try:
        sender = getattr(message, "from_user", None)
        user_id = getattr(sender, "id", None)
        if not interface_name or user_id is None:
            return None

        from core.interfaces_registry import get_interface_registry

        registry = get_interface_registry()
        if registry.get_trainer_id(interface_name) is None:
            return None
        return bool(registry.is_trainer(interface_name, user_id))
    except Exception:
        return None


def is_verified_private_owner_turn(
    message: Any,
    interface_name: str | None,
    interface_path: str | None = None,
    context_memory: Any = None,
) -> bool:
    """Whether this turn is a foreground private chat with the interface owner.

    Fail-closed verification used by the prompt renderer for owner-scoped blocks
    (``prompt.contribute`` slot ``current_turn``):

    * a message and interface are present, and it is not a Grillo beat or other
      autonomous/internal prompt (checked structurally via beat flags, the
      ``grillo`` path prefix, or routing metadata, never message text);
    * the chat kind is a direct message (``resolve_chat_kind`` returns ``"dm"``)
      rather than a group/channel;
    * the sender is the configured trainer/owner for this interface
      (``sender_is_trainer`` returns a definite ``True``; unknown is a refusal,
      never an allow).

    Any error or partial metadata returns ``False``.
    """
    try:
        if message is None or not interface_name:
            return False
        if getattr(message, "grillo_beat", False):
            return False
        if context_memory is not None:
            if not isinstance(context_memory, dict):
                return False
            if context_memory.get("grillo_beat") or context_memory.get("beat_type"):
                return False
        path = interface_path or getattr(message, "interface_path", None) or ""
        if isinstance(path, str) and path.startswith("grillo"):
            return False
        if resolve_chat_kind(message, path or None) != DM:
            return False
        return sender_is_trainer(message, interface_name) is True
    except Exception:
        return False


def resolve_chat_title(message: Any) -> str | None:
    """The chat's title as the interface reported it, when it did."""
    title = getattr(getattr(message, "chat", None), "title", None)
    if isinstance(title, str) and title.strip():
        return title.strip()
    return None
