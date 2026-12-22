"""The post-turn debrief hook for extensions (capability ``debrief.contribute``).

Plugins receive ``on_debrief(...)`` in-process after the actions of a turn have run.
An extension gets the same moment through a Core-to-extension call:

    ``{"turn": {...}, "replies": [...], "cortex_scope": "trainer"|"grillo"|"vessel"|"",
       "processed_actions": ["send_message", ...], "failed_actions": [...]}``

``replies`` are the message texts that were actually delivered to the turn's chat
extracted with the same rules the old in-process plugins used (never the raw model
output, so unsent or failed messages are not in it).  The call is bounded by
``CALL_TIMEOUT``; a slow or failing extension is logged and skipped.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping
from typing import Any

CAP_DEBRIEF = "debrief.contribute"
#: The extension may make its own bounded model call (``model.complete``) while handling it.
CALL_TIMEOUT = 30.0
MAX_REPLIES = 8
MAX_REPLY_CHARS = 5000


def delivered_replies(processed_actions: Any, scope: str) -> list[str]:
    """The texts of message actions that were delivered to ``scope`` this turn."""
    if not isinstance(scope, str) or not scope:
        return []
    try:
        from core.interface_path_utils import extract_legacy_ids
        from core.message_registry import is_message_action
    except Exception:
        return []
    replies: list[str] = []
    seen: set[bytes] = set()
    budget = MAX_REPLY_CHARS
    for action in processed_actions or []:
        if not isinstance(action, dict) or not is_message_action(action.get("type")):
            continue
        payload = action.get("payload") or {}
        if not isinstance(payload, Mapping) or not isinstance(payload.get("text"), str):
            continue
        text = payload["text"]
        if not text:
            continue
        if payload.get("interface_path", scope) != scope:
            continue
        if action["type"] != "send_message":
            try:
                ids = extract_legacy_ids(scope)
            except Exception:
                continue
            if action["type"] != "message_" + str(ids.get("interface")):
                continue
            if any(
                payload.get(key) is not None and str(payload[key]) != str(ids.get(key))
                for key in ("chat_id", "thread_id")
            ):
                continue
        signature = hashlib.sha256(text.encode()).digest()
        if signature in seen:
            continue
        snippet = text[:budget]
        if not snippet:
            break
        seen.add(signature)
        replies.append(snippet)
        budget -= len(snippet)
        if len(replies) >= MAX_REPLIES or budget <= 0:
            break
    return replies


def build_debrief_payload(
    processed_actions: Any,
    failed_actions: Any,
    context: Any,
    original_message: Any,
) -> dict[str, Any] | None:
    from core.extensions.turn_info import turn_snapshot

    snapshot = turn_snapshot(original_message, context)
    path = snapshot.get("interface_path") or ""
    if not path:
        return None
    try:
        from core.config import derive_cortex_scope

        scope = derive_cortex_scope(context) or ""
    except Exception:
        scope = ""

    def types(actions: Any) -> list[str]:
        out: list[str] = []
        for action in actions or []:
            if isinstance(action, dict):
                name = action.get("type") or action.get("action")
                if isinstance(name, str) and name:
                    out.append(name[:60])
            if len(out) >= 20:
                break
        return out

    return {
        "turn": snapshot,
        "replies": delivered_replies(processed_actions, path),
        "cortex_scope": scope,
        "processed_actions": types(processed_actions),
        "failed_actions": types(failed_actions),
    }


async def notify_debrief(
    processed_actions: Any,
    failed_actions: Any,
    results: Any,
    context: Any,
    original_message: Any,
) -> None:
    """Call every connected extension that can take part in the debrief."""
    try:
        from core.extensions.runtime import get_extension_runtime

        runtime = get_extension_runtime()
    except Exception:
        runtime = None
    if runtime is None:
        return
    sessions = [
        session
        for session in runtime.gateway.sessions.values()
        if session.allowed(CAP_DEBRIEF)
    ]
    if not sessions:
        return
    payload = build_debrief_payload(
        processed_actions, failed_actions, context, original_message
    )
    if payload is None:
        return

    async def ask(session: Any) -> None:
        if getattr(session.peer, "closed", False):
            return
        try:
            await session.call(CAP_DEBRIEF, payload, timeout=CALL_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - one extension must not stop the debrief
            from core.logging_utils import log_warning

            log_warning(
                f"[extensions] {session.extension_id}: debrief.contribute failed: "
                f"{type(exc).__name__}"
            )

    await asyncio.gather(*(ask(session) for session in sessions))
