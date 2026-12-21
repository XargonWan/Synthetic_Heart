"""The two gates a background beat's message passes before it is delivered.

A beat (an observer run, a reflection, a scheduled delivery) is the persona speaking
on its own, so before its line reaches a chat two questions are asked:

* **public-chat gate** — may an *internal* beat speak into a public chat where the
  synth spoke last (``GRILLO_SUPPRESS_INACTIVE``) or with text close to what is
  already there (``GRILLO_DUP_SIMILARITY_THRESHOLD``)? Outbound beats are exempt:
  starting a conversation is what they are for.
* **repeat gate** — is the synth saying again what it already said in that chat?
  Every beat, every chat type: nothing may deliver a line the synth has just said.

Both read the chat history the Core writes (``chat_history_cache``), never message
meaning. They live in the Core because every delivery path must pass them: the
unified ``send_message`` dispatch (``core.action_parser``) and the legacy
``message_*`` path (``plugins/message_plugin``). Before this module the gates were
only on the legacy path, so a beat's ``send_message`` delivered a verbatim repeat
into a Telegram group (live 2026-12-20).

The owner of the beats records a suppression where it wants through
:func:`register_suppression_recorder`; the Core names no plugin.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from difflib import SequenceMatcher
from typing import Any

from core.beat_utils import is_outbound_beat
from core.config_manager import config_registry
from core.interface_traits import traits_for
from core.logging_utils import log_debug, log_info

# Names that mark a cached chat row as the synth's own output. The structural
# marker is ``sender_id == "self"`` (what the chat cache writes for its own
# messages); the name hints cover rows written by older paths.
_SYNTH_SENDER_NAME_HINTS = ("rekku", "synth", "bot")

SuppressionRecorder = Callable[[Any, str], Awaitable[None]]
_recorders: list[SuppressionRecorder] = []


def register_suppression_recorder(recorder: SuppressionRecorder) -> None:
    """Be told ``(activity_log_id, reason)`` when a beat's message is held back."""
    if recorder not in _recorders:
        _recorders.append(recorder)


async def record_suppression(activity_log_id: Any, reason: str) -> None:
    for recorder in list(_recorders):
        try:
            await recorder(activity_log_id, reason)
        except Exception as exc:  # noqa: BLE001 - a recorder never blocks delivery
            log_debug(f"[beat_guard] suppression recorder failed: {exc}")


def is_synth_authored(row: Any) -> bool:
    """Whether a cached chat-history row was written by the synth.

    Shared by both gates so "who spoke last" and "what did the synth itself say" are
    decided by one definition.
    """
    if not isinstance(row, dict):
        return False
    sender_name = str(row.get("sender_name") or row.get("username") or "").lower()
    sender_id = str(row.get("sender_id") or row.get("user_id") or "")
    return sender_id == "self" or any(
        k in sender_name for k in _SYNTH_SENDER_NAME_HINTS
    )


def is_beat(context: Any) -> bool:
    return isinstance(context, dict) and bool(
        context.get("grillo_beat")
        or context.get("activity_log_id")
        or context.get("grillo_activity_log_id")
    )


def activity_log_id_of(context: Any) -> Any:
    if not isinstance(context, dict):
        return None
    return context.get("activity_log_id") or context.get("grillo_activity_log_id")


def _similarity_threshold() -> float:
    return float(
        config_registry.get_value(
            "GRILLO_DUP_SIMILARITY_THRESHOLD",
            0.85,
            label="Grillo Duplicate Similarity Threshold",
            description=(
                "Similarity threshold above which Grillo suppresses outbound messages that are too close to recent public-chat text."
            ),
            value_type=float,
            group="grillo",
            component="grillo_impl",
        )
    )


async def public_chat_block_reason(
    *,
    interface_name: str,
    target: Any,
    target_interface_path: str,
    text: str,
) -> str | None:
    """Reason an internal beat must not speak into a public chat, or ``None``.

    Public chats are the ones whose interface declares negative chat ids as groups
    (Telegram), and Reddit/Matrix rooms. Private chats are not covered: a DM the
    synth answered is a normal conversation, and the repeat gate covers it.
    """
    from core.chat_history_cache import get_last_message, load_chat_history

    try:
        suppress_enabled = config_registry.get_value(
            "GRILLO_SUPPRESS_INACTIVE",
            True,
            label="Suppress Grillo outbound messages when last message is from synth",
            description=(
                "When enabled, Grillo will skip outbound messages if the most recent message in the target chat was sent by the synth."
            ),
            group="grillo",
            component="grillo_impl",
        )
    except Exception:
        suppress_enabled = True

    is_public = False
    if (
        interface_name
        and target
        and traits_for(interface_name).negative_chat_id_is_group
    ):
        try:
            if int(target) < 0:
                is_public = True
        except Exception:
            pass
    elif interface_name in ["reddit", "matrix"] and target:
        is_public = True

    if not is_public:
        return None

    last = await get_last_message(target_interface_path)
    if last and is_synth_authored(last) and suppress_enabled:
        log_info(
            f"[beat_guard] Suppressing beat message to {target_interface_path} (last msg from synth)"
        )
        return "last msg from synth"

    threshold = _similarity_threshold()
    candidate_text = str(text or "").strip().lower()
    if not candidate_text:
        return None
    recent_history = await load_chat_history(target_interface_path)
    for entry in recent_history or []:
        if not isinstance(entry, dict):
            continue
        previous_text = str(entry.get("text") or "").strip().lower()
        if not previous_text:
            continue
        similarity = SequenceMatcher(None, candidate_text, previous_text).ratio()
        if similarity >= threshold:
            log_info(
                f"[beat_guard] Suppressing beat message to {target_interface_path} (similarity={similarity:.2f})"
            )
            return f"duplicate similarity={similarity:.2f}"
    return None


async def repeats_own_last_line(
    *, target_interface_path: str, text: str
) -> float | None:
    """Similarity when ``text`` repeats one of the synth's own lines in that chat.

    Compares only against rows the synth authored, so a beat that echoes what the
    *human* said is never held back. Fail-open: a history-read error allows the send.
    """
    from core.chat_history_cache import load_chat_history

    candidate_text = str(text or "").strip().lower()
    if not candidate_text:
        return None
    try:
        threshold = _similarity_threshold()
        recent_history = await load_chat_history(target_interface_path)
        for entry in recent_history or []:
            if not is_synth_authored(entry):
                continue
            previous_text = str(entry.get("text") or "").strip().lower()
            if not previous_text:
                continue
            similarity = SequenceMatcher(None, candidate_text, previous_text).ratio()
            if similarity >= threshold:
                return similarity
    except Exception as e:
        log_debug(f"[beat_guard] Repeat-of-own-line check failed: {e}")
    return None


async def beat_block_reason(
    *,
    context: Any,
    interface_name: str,
    target: Any,
    target_interface_path: str,
    text: str,
) -> str | None:
    """Why a beat's message must not be delivered, or ``None`` to deliver it.

    Not a beat, or the WebUI (it keeps its own bubble bookkeeping): ``None``. The
    suppression is logged and recorded; a failing check allows the send.
    """
    if not is_beat(context) or "webui" in (interface_name or "").lower():
        return None
    reason: str | None = None
    try:
        if not is_outbound_beat(context.get("beat_type")):
            reason = await public_chat_block_reason(
                interface_name=interface_name,
                target=target,
                target_interface_path=target_interface_path,
                text=text,
            )
        if reason is None:
            similarity = await repeats_own_last_line(
                target_interface_path=target_interface_path, text=text
            )
            if similarity is not None:
                log_info(
                    f"[beat_guard] Suppressing beat message to {target_interface_path} "
                    f"(repeat of the synth's own line, similarity={similarity:.2f})"
                )
                reason = f"repeat of own last line similarity={similarity:.2f}"
    except Exception as e:
        log_debug(f"[beat_guard] beat suppression check failed: {e}")
        return None
    if reason is not None:
        await record_suppression(activity_log_id_of(context), reason)
    return reason
