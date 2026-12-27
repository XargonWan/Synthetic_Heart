import asyncio
from dataclasses import dataclass
import inspect
import time
import queue as _thread_queue
import heapq
import re
from datetime import datetime
from typing import Any, cast
import traceback
from types import SimpleNamespace

from core import (
    bot_ward,
    chat_activity,
    plugin_instance,
    rate_limit,
    stats_registry,
    turn_cards,
)
from core.beat_utils import is_outbound_beat
from core.logging_utils import log_debug, log_error, log_warning, log_info
from core.mention_utils import is_message_for_bot
from core.reaction_handler import react_when_mentioned, get_reaction_emoji
from core.core_initializer import INTERFACE_REGISTRY
from core.interfaces_registry import get_interface_registry
from core.chat_context_manager import get_context_memory
from core.session_meta import (
    set_session_meta as set_session_meta_fn,
    get_session_meta as get_session_meta_fn,
)
from plugins.blocklist import is_user_blocked
from core.interface_paths import get_name_resolver
from core.user_utils import ensure_message_user_fields
from core.variables_engine import register_exposed_var
from core.voice_reply import is_voice_reply

# Use a priority queue so events can be processed before regular messages.
#
# Priority scale: a plain 0–12 numeric axis where HIGHER = MORE URGENT.
# The names are deliberately generic (broad-scope) — the *meaning* lives in the
# comments, not in narrow feature-bound names. Producers pick the closest band.
#
# NOTE ON HEAP ORDERING: the underlying ``asyncio.PriorityQueue`` is a min-heap
# (lowest key popped first). To make "higher = more urgent" work we push the
# NEGATED priority as the heap key via ``_heap_key`` — never push a raw priority
# value. The monotonic ``_counter`` stays the FIFO tie-break.
#
# NOTE ON VALUES: producers reference these constants **by name**, never by the
# raw integer, so the exact numbers are free to be re-spaced. REFLECTION was
# inserted between HIGH and URGENT so a Vessel "stop and think about my goal"
# turn can jump ahead of ordinary in-world player chat yet still yield to a
# real-world emergency/safety notification. CALL was later slotted between
# REFLECTION and HIGH (bumping REFLECTION→10, URGENT→11, EMERGENCY→12): a live
# audio/video call is a person waiting in real time, so its turns rank above all
# chat but still yield to a rift/vessel reflection and to urgent notifications.
# BACKGROUND(2) was split below LOW(3) so G.R.I.L.L.O. background beats sit at
# the absolute bottom and never contend with anything else.
PRIORITY_EMERGENCY = 12  # Reserved top band — a real emergency, above everything
PRIORITY_URGENT = 11  # Calendar reminders, auto_response(priority=True), safety
PRIORITY_REFLECTION = 10  # Vessel "pause & reflect on my goal" turn (above calls)
PRIORITY_CALL = 9  # A turn inside a live audio/video call (above all chat)
PRIORITY_HIGH = 8  # Direct prioritised human input (e.g. in-world player chat)
PRIORITY_TRAINER = 7  # The trainer — must always reach Synth promptly
PRIORITY_ELEVATED = 6  # Time-bound background turns an extension starts (e.g. live commentary); never above people
PRIORITY_GENERAL = 5  # Ordinary user chat (telegram/matrix/webui/HTTP API…)
PRIORITY_AMBIENT = 4  # Autonomous vessel perceptions / will-beats (below humans)
PRIORITY_LOW = 3  # Background-adjacent (web-search 2nd-pass, misc fallback)
PRIORITY_BACKGROUND = 2  # G.R.I.L.L.O. beats — absolute bottom, never starves anything

# Anything at or below this band is treated as background/cancellable by the
# consumer loop (run without blocking user-facing traffic, cancellable when a
# user message arrives for the same interface_path).
PRIORITY_BACKGROUND_THRESHOLD = PRIORITY_LOW


def _heap_key(priority_val: int) -> int:
    """Convert a semantic priority (higher = more urgent) to a min-heap key.

    The queue is a min-heap, so we negate: the most urgent (largest) semantic
    value becomes the smallest heap key and is popped first.
    """
    return -int(priority_val)


# Human-readable label for each priority band, keyed by the semantic value.
# Used only for display (e.g. the WebUI Activity → Queue tab); producers still
# reference the numeric constants by name. A value not in the map falls back to
# a plain ``str(priority)`` at the call site.
_PRIORITY_LABELS: dict[int, str] = {
    PRIORITY_EMERGENCY: "Emergency",
    PRIORITY_URGENT: "Urgent",
    PRIORITY_REFLECTION: "Reflection",
    PRIORITY_CALL: "Call",
    PRIORITY_HIGH: "High",
    PRIORITY_TRAINER: "Trainer",
    PRIORITY_ELEVATED: "Elevated",
    PRIORITY_GENERAL: "General",
    PRIORITY_AMBIENT: "Ambient",
    PRIORITY_LOW: "Low",
    PRIORITY_BACKGROUND: "Background",
}


def priority_value(label: object) -> int | None:
    """The numeric band of a display label (the inverse of :func:`priority_label`).

    Turn cards store only the label; the WebUI shows ``N - Label``. ``None`` when the
    label is unknown.
    """
    for value, name in _PRIORITY_LABELS.items():
        if name == label:
            return value
    return None


def priority_label(priority_val: int) -> str:
    """Return a human-readable name for a semantic priority band."""
    try:
        return _PRIORITY_LABELS.get(int(priority_val), str(priority_val))
    except (TypeError, ValueError):
        return str(priority_val)


_queue: asyncio.PriorityQueue | None = None
_queue_loop: asyncio.AbstractEventLoop | None = None
_lock: asyncio.Lock | None = None
_lock_loop: asyncio.AbstractEventLoop | None = None
_consumer_task: asyncio.Task | None = None
_supervisor_task: asyncio.Task | None = None
_shutdown_requested: bool = False  # True only when a deliberate stop() was called
_counter = 0  # Monotonic counter to prevent dict comparison when priorities are equal

# Watchdog: how often the supervisor checks the consumer is still alive.
_SUPERVISOR_INTERVAL_SECONDS = 5.0

# In-flight item tracking for that watchdog. A stalled LLM generation keeps the
# consumer task ALIVE for as long as the generation budget allows, so
# ``task.done()`` cannot see the freeze: the supervisor would report a perfectly
# healthy consumer while every chat, event and beat sat unprocessed behind it
# (observed live: one stalled provider request silently swallowed two of the
# user's messages, with nothing in synth.log to say why). These globals let the
# supervisor NAME the item that is stuck instead.
#
# Reported at most once per item, and never on a turn that finished: the label is
# set immediately before the heavy handling block and cleared in that block's
# ``finally``, so an early retry/rate-limit ``continue`` can never leave it set.
_CONSUMER_STALL_WARN_SECONDS = 300.0
_in_flight_label: str | None = None
_in_flight_started_at: float = 0.0
_in_flight_reported: bool = False
# What the statistics say of the item in flight: its interface and kind, and whether its turn failed.
_in_flight_meta: dict[str, str] = {}
_in_flight_failed: bool = False
# The item being worked on and its priority band, kept so the queue view can keep
# showing it until its turn is completed (it has already left the heap).
_in_flight_item: dict[str, Any] | None = None
_in_flight_priority: int | None = None
# When the consumer last finished an item (monotonic); None until it has finished one.
_last_item_finished_at: float | None = None


def _item_label(item: dict[str, Any] | None) -> str:
    """Return a short, log-safe description of a queue item."""
    if not isinstance(item, dict):
        return "an unknown item"
    chat_id = item.get("chat_id")
    interface = item.get("interface")
    label = f"chat {chat_id}" if chat_id is not None else "an unknown item"
    if interface:
        label = f"{label} ({interface})"
    return label


def _note_item_in_flight(
    item: dict[str, Any] | None, priority: int | None = None
) -> None:
    """Record the item the consumer is now working on."""
    global \
        _in_flight_label, \
        _in_flight_started_at, \
        _in_flight_reported, \
        _in_flight_meta, \
        _in_flight_failed, \
        _in_flight_item, \
        _in_flight_priority
    _in_flight_item = item if isinstance(item, dict) else None
    _in_flight_priority = priority
    _in_flight_label = _item_label(item)
    _in_flight_started_at = time.monotonic()
    _in_flight_reported = False
    _in_flight_failed = False
    try:
        data = item if isinstance(item, dict) else {}
        path = str(data.get("interface_path") or "")
        if data.get("vessel_player_chat"):
            kind = "vessel_chat"
        elif data.get("vessel_reflection") or data.get("vessel_appraisal"):
            kind = "vessel_reflection"
        elif path.startswith("vessel"):
            kind = "vessel"
        else:
            kind = "chat"
        _in_flight_meta = {
            "interface": str(data.get("interface") or "unknown"),
            "kind": kind,
        }
        enqueued_at = data.get("timestamp")
        if enqueued_at is not None:
            stats_registry.observe(
                "turn.wait_seconds",
                max(0.0, time.time() - float(enqueued_at)),
                **_in_flight_meta,
            )
        stats_registry.gauge("queue.depth", _get_queue().qsize())
    except Exception:  # pragma: no cover - a statistic never blocks a turn
        pass
    _begin_turn_card(item, priority)


def _begin_turn_card(item: dict[str, Any] | None, priority: int | None) -> None:
    """Start the turn's card (``core.turn_cards``). Fail-open: it never touches the turn."""
    try:
        if not isinstance(item, dict):
            return
        entry = _snapshot_entry(
            item,
            int(priority) if priority is not None else PRIORITY_GENERAL,
            0,
            time.time(),
            "processing",
        )
        turn_cards.begin(
            kind=_in_flight_meta.get("kind", "chat"),
            interface=str(entry.get("interface") or "unknown"),
            interface_path=entry.get("interface_path"),  # type: ignore[arg-type]
            chat_name=entry.get("chat_name"),  # type: ignore[arg-type]
            priority_label=entry.get("priority_label"),  # type: ignore[arg-type]
            trigger={
                "text": entry.get("text_preview"),
                "chat_id": entry.get("chat_id"),
                "thread_name": entry.get("thread_name"),
                "call": entry.get("call"),
            },
            queued_at=entry.get("enqueued_at"),  # type: ignore[arg-type]
            merged=int(entry.get("merged_count") or 1),  # type: ignore[call-overload]
        )
    except Exception:  # pragma: no cover - a card never blocks a turn
        pass


def _note_turn_failed(reason: str | None = None) -> None:
    """The item in flight did not get a turn through (an error or a timeout): the statistics count it as failed.

    ``reason`` is what its card says when no answer arrived."""
    global _in_flight_failed
    _in_flight_failed = True
    turn_cards.mark_failed(reason)
    if reason:
        turn_cards.note_failure("turn", reason)


def _clear_item_in_flight() -> None:
    """Clear the in-flight item once its handling block has finished."""
    global \
        _in_flight_label, \
        _in_flight_reported, \
        _last_item_finished_at, \
        _in_flight_item, \
        _in_flight_priority
    try:
        if _in_flight_label:
            meta = dict(_in_flight_meta)
            stats_registry.incr(
                "turns.failed" if _in_flight_failed else "turns.ok", **meta
            )
            stats_registry.observe(
                "turn.seconds", time.monotonic() - _in_flight_started_at, **meta
            )
    except Exception:  # pragma: no cover
        pass
    turn_cards.finish(failed=_in_flight_failed)
    _in_flight_label = None
    _in_flight_reported = False
    _in_flight_item = None
    _in_flight_priority = None
    _last_item_finished_at = time.monotonic()


def consumer_idle_seconds(*, ignore_queued: bool = False) -> float:
    """How long the consumer has had nothing to do: 0.0 while an item is in flight or anything is queued,
    ``inf`` if it has never finished one (nothing ran yet).

    Lets a producer of OPTIONAL work (an autonomous beat) wait until the engine has really rested, so a human's
    message never lands behind a turn nobody asked for: a heap orders what runs NEXT, it cannot pull a running
    generation back (Zen cannot be cancelled at all).

    ``ignore_queued=True`` disregards items waiting in the queue (only an in-flight turn counts as busy), for
    callers whose work is queued FIFO behind chat anyway and must not be held back by that backlog.
    """
    if _in_flight_label:
        return 0.0
    queue = _queue
    try:
        if not ignore_queued and queue is not None and queue.qsize() > 0:
            return 0.0
    except Exception:  # pragma: no cover - defensive
        return 0.0
    if _last_item_finished_at is None:
        return float("inf")
    return max(0.0, time.monotonic() - _last_item_finished_at)


def _stalled_item_report() -> tuple[str, float] | None:
    """Return ``(label, seconds)`` while the consumer looks stalled, else None."""
    global _in_flight_reported
    if not _in_flight_label or _in_flight_reported:
        return None
    elapsed = time.monotonic() - _in_flight_started_at
    if elapsed < _CONSUMER_STALL_WARN_SECONDS:
        return None
    _in_flight_reported = True
    return _in_flight_label, elapsed


@dataclass(slots=True)
class _BackgroundTaskEntry:
    task: asyncio.Task
    cancel_on_user_message: bool = True


# Track running LOW_PRIORITY background tasks by interface_path so they can be
# cancelled when a higher-priority (user) message arrives for the same chat.
# This prevents duplicate responses when a grillo outreach beat and a user
# message target the same interface_path concurrently.
_bg_tasks: dict[str, _BackgroundTaskEntry] = {}

_GRILLO_ACTIVITY_MESSAGE_ID_RE = re.compile(r"^grillo_[a-z_]+_(\d+)$")


def _should_cancel_low_priority_on_user_message(context: object) -> bool:
    if not isinstance(context, dict):
        return True
    context_dict = cast(dict[str, object], context)
    return not (
        bool(context_dict.get("grillo_beat"))
        and is_outbound_beat(context_dict.get("beat_type"))
    )


def _is_beat_message(context: object) -> bool:
    """Return True when a queued message is a Grillo beat, not a user message.

    A beat must never pre-empt another beat. The diary consolidator and the
    observer beat both run on ``grillo/-1`` seconds apart, and the observer's
    arrival used to cancel the consolidator mid model call: observed live, the
    consolidation was cancelled ~12s in on every run, so the day was never
    merged and its ``update_diary_entry`` never ran. Only a real user message
    pre-empts a running background beat.
    """
    if not isinstance(context, dict):
        return False
    context_dict = cast(dict[str, object], context)
    return bool(context_dict.get("grillo_beat"))


def _should_cancel_background_task(
    entry: object,
    *,
    context: object,
) -> bool:
    """Whether an incoming item should cancel a running background task.

    Three conditions, all structural: the task must be flagged cancellable, it
    must still be running, and the incoming item must be a real user message —
    a Grillo beat never pre-empts another Grillo beat (see ``_is_beat_message``).
    """
    if entry is None:
        return False
    task = getattr(entry, "task", None)
    if task is None or getattr(task, "done", lambda: True)():
        return False
    if not bool(getattr(entry, "cancel_on_user_message", False)):
        return False
    return not _is_beat_message(context)


def _extract_grillo_activity_log_id(message: object) -> int | None:
    """Recover a Grillo activity id from a synthetic message id when needed."""
    message_id = getattr(message, "message_id", None)
    if not isinstance(message_id, str):
        return None
    match = _GRILLO_ACTIVITY_MESSAGE_ID_RE.match(message_id.strip())
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


async def _reply_context_from_message(message: object) -> dict[str, str] | None:
    """Extract the quoted-reply context from a queued inbound message.

    When the user REPLIES to an earlier message, the interfaces attach the
    platform reply payload on ``message.reply_to_message`` (platform wrapper,
    an interface's SimpleNamespace, Matrix fallback-parse namespace).
    The Agent Lane never sees that attribute — its prompt is built only from
    goal + observations + context — so without this the model answers a quote
    it cannot read. Returns ``{"sender_name", "text"}`` or None. The text is the
    quoted message's text, or for media what Iris saw in it
    (``core.quoted_message.quote_text``). Purely structural (attribute reads),
    no keyword logic.
    """
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return None
    from core.quoted_message import quote_text

    text = await quote_text(reply, getattr(message, "interface_path", None))
    if not text:
        return None
    sender = getattr(reply, "from_user", None)
    sender_name = (
        getattr(sender, "full_name", None)
        or getattr(sender, "username", None)
        or "Unknown"
    )
    return {"sender_name": str(sender_name), "text": text}


def _get_queue() -> asyncio.PriorityQueue:
    global _queue, _queue_loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        if _queue is None:
            raise RuntimeError(
                "[QUEUE] Cannot create message queue without a running event loop"
            )
        return _queue

    if _queue is None:
        _queue = asyncio.PriorityQueue()
        _queue_loop = current_loop
        return _queue

    if _queue_loop is not current_loop:
        old_items = list(_queue._queue)
        log_warning(
            "[QUEUE] Existing queue is bound to a different event loop; "
            "recreating queue on the current loop"
        )
        _queue = asyncio.PriorityQueue()
        _queue_loop = current_loop
        if old_items:
            _queue._queue.extend(old_items)
            heapq.heapify(_queue._queue)

    return _queue


register_exposed_var(
    "QUEUE_COALESCE_ENABLED",
    label="Merge Queued Messages of the Same Chat",
    default=True,
    value_type=bool,
    ui_type="bool",
    description=(
        "While a turn is slow, messages that pile up in the queue with the exact same "
        "interface path are merged into one queue element, so a single turn answers "
        "them all. The turn already being processed is never touched."
    ),
    scope="core",
    component="message_queue",
    advanced=True,
)
register_exposed_var(
    "QUEUE_COALESCE_MAX_ITEMS",
    label="Max Messages Merged Into One Queue Element",
    default=20,
    value_type=int,
    ui_type="number",
    description=(
        "Upper bound on the messages merged into one queued element. Beyond it the "
        "next message starts a new element, which then collects the following ones."
    ),
    scope="core",
    component="message_queue",
    advanced=True,
)

_COALESCE_MAX_DEFAULT = 20


def _coalesce_settings() -> tuple[bool, int]:
    """Return ``(enabled, max_items)`` for queue-time merging; defaults on any error."""
    try:
        from core.config_manager import config_registry

        enabled = bool(
            config_registry.get_value(
                "QUEUE_COALESCE_ENABLED",
                True,
                value_type=bool,
                component="message_queue",
            )
        )
        max_items = int(
            config_registry.get_value(
                "QUEUE_COALESCE_MAX_ITEMS",
                _COALESCE_MAX_DEFAULT,
                value_type=int,
                component="message_queue",
            )
        )
    except Exception:  # pragma: no cover - defensive
        return True, _COALESCE_MAX_DEFAULT
    return enabled, max(0, max_items)


def _coalescible(item: dict) -> bool:
    """True when ``item`` may be merged into (or absorb) another pending element.

    Purely structural, never keyword based. Excluded: turns that own their own
    lifecycle (live calls, scheduled/urgent events, vessel reflection, appraisal and
    idle beats), anything a caller waits on (``response_future``/``media_future``),
    Synth's autonomous vessel perceptions (superseded by
    :func:`_supersede_pending_vessel_beats` instead) and any other ``no_compact``
    item. A vessel player chat is ``no_compact`` on purpose but may merge with other
    player chats of the same path (never with perceptions, see the key check in
    :func:`_try_coalesce_pending`).
    """
    if item.get("call") or item.get("call_id") or item.get("priority"):
        return False
    if (
        item.get("vessel_reflection")
        or item.get("vessel_appraisal")
        or item.get("vessel_idle_beat")
    ):
        return False
    if item.get("media_future") is not None or item.get("response_future") is not None:
        return False
    is_player_chat = bool(item.get("vessel_player_chat"))
    if item.get("interface") == "vessel" and not is_player_chat:
        return False
    if item.get("no_compact") and not is_player_chat:
        return False
    path = item.get("interface_path")
    return isinstance(path, str) and bool(path) and item.get("message") is not None


def _try_coalesce_pending(item: dict, priority_val: int) -> bool:
    """Merge ``item`` into a pending queue element of the very same chat.

    A slow turn lets many messages of one chat pile up, each costing a whole LLM
    turn. When a *pending* element exists with the **identical** ``interface_path``
    (plus same interface, thread and priority band) ``item`` is appended to its
    ``absorbed`` list instead of being queued: the queue shows one element and the
    consumer answers all the messages in a single turn. The element in flight has
    already left the heap, so it is never touched.

    Synchronous on purpose (no ``await``): it is atomic with the ``put`` that follows
    in :func:`enqueue`. Returns ``True`` when ``item`` was absorbed (or dropped as a
    duplicate) and must not be put on the heap.
    """
    enabled, max_items = _coalesce_settings()
    if not enabled or max_items <= 0 or not _coalescible(item):
        return False

    key = _heap_key(priority_val)
    is_player_chat = bool(item.get("vessel_player_chat"))
    target: dict | None = None
    target_counter = -1
    heap = getattr(_get_queue(), "_queue", None)
    if not isinstance(heap, list):
        return False
    for entry in heap:
        try:
            entry_key, counter_val, cand = entry
        except (TypeError, ValueError):
            continue
        if (
            not isinstance(cand, dict)
            or entry_key != key
            or cand.get("interface_path") != item.get("interface_path")
            or cand.get("interface") != item.get("interface")
            or cand.get("thread_id") != item.get("thread_id")
            or bool(cand.get("vessel_player_chat")) != is_player_chat
            or not _coalescible(cand)
            or len(cand.get("absorbed") or ()) >= max_items
        ):
            continue
        if counter_val > target_counter:
            target, target_counter = cand, counter_val
    if target is None:
        return False

    mid = getattr(item.get("message"), "message_id", None)
    if mid:
        known = [target, *(target.get("absorbed") or [])]
        if any(getattr(e.get("message"), "message_id", None) == mid for e in known):
            log_debug(f"[QUEUE] Dropped duplicate message {mid} already queued")
            return True

    target.setdefault("absorbed", []).append(item)
    target["last_timestamp"] = item["timestamp"]
    log_debug(
        f"[QUEUE] Merged message into pending element of '{item.get('interface_path')}' "
        f"({1 + len(target['absorbed'])} messages)"
    )
    return True


def _drop_stale_vessel_perceptions(world_chat_id: str) -> None:
    """Remove queued autonomous vessel perceptions for one world scope.

    Synth's own in-world perceptions (will beats, sightings) are produced on a
    fast timer but consumed slowly on a heavy engine, so they accumulate. When a
    real player speaks to Synth in-world, those pending autonomous beats are
    stale — a will beat is only meaningful *now* — and would otherwise force the
    player chat to wait one full slow turn per queued beat. We drop them so the
    player is answered promptly. Never touches the player chat itself (kept by
    the ``vessel_player_chat`` flag) nor any non-vessel traffic. Best-effort and
    fully guarded; a failure leaves the queue untouched.
    """
    if _queue is None:
        return
    heap = _queue._queue
    if not heap:
        return

    kept: list = []
    dropped = 0
    for entry in heap:
        try:
            _prio, _counter_val, entry_item = entry
        except (TypeError, ValueError):
            kept.append(entry)
            continue
        is_vessel = (
            isinstance(entry_item, dict) and entry_item.get("interface") == "vessel"
        )
        same_world = (
            isinstance(entry_item, dict) and entry_item.get("chat_id") == world_chat_id
        )
        is_player = isinstance(entry_item, dict) and entry_item.get(
            "vessel_player_chat"
        )
        # Drop only Synth's own autonomous perceptions for THIS world.
        if is_vessel and same_world and not is_player:
            dropped += 1
            continue
        kept.append(entry)

    if dropped:
        heap[:] = kept
        heapq.heapify(heap)
        # Keep the Queue's unfinished-task accounting consistent: each pruned
        # item was ``put`` (incrementing the counter) but will never be
        # ``get``/``task_done``. Guarded — internal attr may vary across
        # Python versions.
        try:
            for _ in range(dropped):
                if getattr(_queue, "_unfinished_tasks", 0) > 0:
                    _queue._unfinished_tasks -= 1
            if getattr(_queue, "_unfinished_tasks", 1) == 0:
                _queue._finished.set()
        except Exception:  # pragma: no cover - defensive
            pass
        log_debug(
            f"[QUEUE] Pruned {dropped} stale autonomous vessel perception(s) "
            f"for '{world_chat_id}' ahead of an in-world player chat"
        )


def _supersede_pending_vessel_beats(world_chat_id: str) -> None:
    """Drop older autonomous vessel perceptions superseded by a fresh one.

    Synth's own in-world will beats/perceptions are produced on a fast timer
    (``VESSEL_WILL_INTERVAL_SEC``) but each turn can take far longer to consume
    on a heavy engine (e.g. Zen), so successive beats pile up behind the
    turn in flight. A will beat only means anything *now*: once a newer one is
    ready, the queued older ones are stale snapshots of a world that has since
    moved on. Left in the queue they would be coalesced together by
    :func:`compact_similar_messages` (same ``chat_id``) into a single turn
    carrying N identical "quiet moment to reflect" prompts, which makes the
    engine emit the *same* line N times in a row.

    So, right before a new autonomous perception for a world is enqueued, we
    drop the ones already queued for that same world. At most one autonomous
    beat is ever pending, so nothing gets coalesced and nothing is repeated.
    Purely structural (interface + world scope + the ``vessel_player_chat``
    flag) — never message text. Player chats and non-vessel traffic are never
    touched. Best-effort and fully guarded.
    """
    if _queue is None:
        return
    heap = _queue._queue
    if not heap:
        return

    kept: list = []
    dropped = 0
    for entry in heap:
        try:
            _prio, _counter_val, entry_item = entry
        except (TypeError, ValueError):
            kept.append(entry)
            continue
        is_vessel = (
            isinstance(entry_item, dict) and entry_item.get("interface") == "vessel"
        )
        same_world = (
            isinstance(entry_item, dict) and entry_item.get("chat_id") == world_chat_id
        )
        is_player = isinstance(entry_item, dict) and entry_item.get(
            "vessel_player_chat"
        )
        # Supersede only Synth's own autonomous perceptions for THIS world; a
        # ``no_compact`` beat is intentionally standalone and is left alone.
        is_no_compact = isinstance(entry_item, dict) and entry_item.get("no_compact")
        if is_vessel and same_world and not is_player and not is_no_compact:
            dropped += 1
            continue
        kept.append(entry)

    if dropped:
        heap[:] = kept
        heapq.heapify(heap)
        # Keep the Queue's unfinished-task accounting consistent (see
        # _drop_stale_vessel_perceptions). Guarded — internal attr may vary.
        try:
            for _ in range(dropped):
                if getattr(_queue, "_unfinished_tasks", 0) > 0:
                    _queue._unfinished_tasks -= 1
            if getattr(_queue, "_unfinished_tasks", 1) == 0:
                _queue._finished.set()
        except Exception:  # pragma: no cover - defensive
            pass
        log_debug(
            f"[QUEUE] Superseded {dropped} older autonomous vessel beat(s) for "
            f"'{world_chat_id}' with a fresher one"
        )


def drop_vessel_queue_for_world(world_chat_id: str) -> int:
    """Remove **every** queued item for a Vessel world when its session ends.

    Called at session teardown (logout / cooldown / connector disconnect). Once
    the session is closed, anything still queued for that ``vessel/<world>``
    scope — autonomous will beats, action beats, sightings, *and* any pending
    player chat — is stale: there is no live embodiment left to act on it, and
    leaving it would either be dispatched into a dead world or, worse, be
    coalesced into the next session's turns. So we drop the whole world scope.

    Unlike :func:`_drop_stale_vessel_perceptions` and
    :func:`_supersede_pending_vessel_beats`, this deliberately also removes the
    player chat (``vessel_player_chat``): the session is over, so those messages
    can no longer be answered in-world. Purely structural (interface + world
    scope) — never message text. Non-vessel traffic is never touched. Returns
    the number of items dropped. Best-effort and fully guarded; a failure leaves
    the queue untouched.
    """
    if _queue is None:
        return 0
    heap = _queue._queue
    if not heap:
        return 0

    kept: list = []
    dropped = 0
    for entry in heap:
        try:
            _prio, _counter_val, entry_item = entry
        except (TypeError, ValueError):
            kept.append(entry)
            continue
        is_vessel = (
            isinstance(entry_item, dict) and entry_item.get("interface") == "vessel"
        )
        # Match the exact world scope OR any deeper per-server scope beneath it
        # (``vessel/<game>`` also purges ``vessel/<game>/<world>``), so a purge
        # keyed on the game token covers the concrete per-server session scope.
        entry_chat = entry_item.get("chat_id") if isinstance(entry_item, dict) else None
        same_world = isinstance(entry_chat, str) and (
            entry_chat == world_chat_id or entry_chat.startswith(f"{world_chat_id}/")
        )
        if is_vessel and same_world:
            dropped += 1
            continue
        kept.append(entry)

    if dropped:
        heap[:] = kept
        heapq.heapify(heap)
        # Keep the Queue's unfinished-task accounting consistent (see
        # _drop_stale_vessel_perceptions). Guarded — internal attr may vary.
        try:
            for _ in range(dropped):
                if getattr(_queue, "_unfinished_tasks", 0) > 0:
                    _queue._unfinished_tasks -= 1
            if getattr(_queue, "_unfinished_tasks", 1) == 0:
                _queue._finished.set()
        except Exception:  # pragma: no cover - defensive
            pass
        log_debug(
            f"[QUEUE] Dropped {dropped} queued vessel item(s) for "
            f"'{world_chat_id}' at session teardown"
        )
    return dropped


def _snapshot_entry(
    item: dict[str, Any], priority_val: int, position: int, now: float, status: str
) -> dict[str, object]:
    """One plain, JSON-safe description of a queue item (never the live ``item``)."""
    # Text preview from the wrapped message object(s), truncated. Guarded — the
    # message may be any interface's object; we only want its ``.text``.
    # A merged element (see ``_try_coalesce_pending``) previews every message it holds.
    absorbed = item.get("absorbed") or []
    merged_count = max(int(item.get("merged_count") or 1), 1 + len(absorbed))
    preview = ""
    try:
        texts = [
            str(getattr(entry.get("message"), "text", "") or "").strip()
            for entry in (item, *absorbed)
        ]
        sep = " ⏎ " if merged_count > 1 else " "
        preview = sep.join(t.replace("\n", sep) for t in texts if t)
        if len(preview) > 240:
            preview = preview[:240] + "…"
    except Exception:  # pragma: no cover - defensive
        preview = ""

    def _as_float(value: object) -> float | None:
        try:
            return float(value) if value is not None else None  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None

    enqueued_at_f = _as_float(item.get("timestamp"))
    last_enqueued_at_f = _as_float(item.get("last_timestamp")) or enqueued_at_f
    age_seconds = (now - enqueued_at_f) if enqueued_at_f is not None else None

    return {
        "position": position,
        "status": status,
        "priority": priority_val,
        "priority_label": priority_label(priority_val),
        "interface": item.get("interface"),
        "interface_path": item.get("interface_path"),
        "chat_id": item.get("chat_id"),
        "chat_name": item.get("chat_name"),
        "thread_name": item.get("message_thread_name"),
        "enqueued_at": enqueued_at_f,
        "last_enqueued_at": last_enqueued_at_f,
        "merged_count": merged_count,
        "age_seconds": age_seconds,
        "text_preview": preview,
        "is_priority": bool(item.get("priority")),
        "call": bool(item.get("call")),
        "vessel_player_chat": bool(item.get("vessel_player_chat")),
        "vessel_reflection": bool(item.get("vessel_reflection")),
        "vessel_appraisal": bool(item.get("vessel_appraisal")),
    }


def snapshot_queue(limit: int = 500) -> list[dict[str, object]]:
    """Return a read-only snapshot of the queue: the item being processed, then the backlog.

    Powers the WebUI Activity → Queue tab. Each entry is a plain, JSON-safe dict
    describing one queued message — never the live ``item`` (which holds the bot,
    the raw message object and futures).

    The item the consumer is working on has already been ``get``-ed off the heap,
    but it is still listed — first, with ``status == "processing"`` and
    ``position == 0`` — until its turn is completed (it succeeded or failed), so
    the view does not lose a message while its (slow) turn runs. The pending
    backlog follows with ``status == "pending"``, in the order the consumer would
    pop it: most urgent first (highest semantic priority), FIFO within a band (via
    the monotonic counter), ``position`` 1-based.

    Best-effort and fully guarded (mirrors the prune helpers): reads a copy of
    the internal heap without a lock, so a rare concurrent mutation can only
    yield a slightly stale snapshot, never an exception. Returns ``[]`` when there
    is nothing in flight and the queue has not been created yet, or on any error.

    Args:
        limit: Maximum number of PENDING items to return (defensive cap for huge
            backlogs). Clamped to ``[1, 5000]``. The in-flight item is always listed.

    Returns:
        A list of dicts, each with: ``position``, ``status`` (``"processing"`` or
        ``"pending"``), ``priority`` (int), ``priority_label`` (str),
        ``interface``, ``interface_path``, ``chat_id``, ``chat_name``,
        ``thread_name``, ``enqueued_at`` (epoch seconds, float), ``age_seconds``
        (float), ``text_preview`` (str, truncated), ``is_priority`` (bool),
        ``call`` (bool) and the structural vessel flags ``vessel_player_chat`` /
        ``vessel_reflection`` / ``vessel_appraisal``. The processing entry also has
        ``processing_seconds``.
    """
    try:
        cap = max(1, min(5000, int(limit)))
    except (TypeError, ValueError):
        cap = 500

    now = time.time()
    out: list[dict[str, object]] = []

    # The item being processed stays visible until its turn is completed.
    try:
        in_flight = _in_flight_item
        if isinstance(in_flight, dict):
            band = _in_flight_priority
            entry = _snapshot_entry(
                in_flight,
                int(band) if band is not None else PRIORITY_GENERAL,
                0,
                now,
                "processing",
            )
            entry["processing_seconds"] = max(
                0.0, time.monotonic() - _in_flight_started_at
            )
            out.append(entry)
    except Exception:  # pragma: no cover - defensive
        pass

    if _queue is None:
        return out

    try:
        # Copy the heap before iterating so a concurrent enqueue/prune cannot
        # mutate it mid-read. Each entry is ``(heap_key, counter, item)``.
        entries = list(_queue._queue)
    except Exception:  # pragma: no cover - defensive
        return out

    # Sort into the exact pop order: min-heap key first (most urgent), then the
    # monotonic counter (FIFO tie-break).
    def _sort_key(entry: object) -> tuple[int, int]:
        try:
            heap_key, counter_val, _item = entry  # type: ignore[misc]
            return (int(heap_key), int(counter_val))
        except (TypeError, ValueError):
            return (0, 0)

    try:
        entries.sort(key=_sort_key)
    except Exception:  # pragma: no cover - defensive
        pass

    for position, entry in enumerate(entries[:cap], start=1):
        try:
            heap_key, _counter_val, item = entry
        except (TypeError, ValueError):
            continue
        if not isinstance(item, dict):
            continue
        out.append(_snapshot_entry(item, -int(heap_key), position, now, "pending"))

    return out


def _get_lock() -> asyncio.Lock:
    global _lock, _lock_loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        if _lock is None:
            raise RuntimeError(
                "[QUEUE] Cannot create lock without a running event loop"
            )
        return _lock

    if _lock is None:
        _lock = asyncio.Lock()
        _lock_loop = current_loop
        return _lock

    if _lock_loop is not current_loop:
        log_warning(
            "[QUEUE] Existing lock is bound to a different event loop; "
            "recreating lock on the current loop"
        )
        _lock = asyncio.Lock()
        _lock_loop = current_loop

    return _lock


class MessageQueue:
    """Minimal thread-safe queue for interfaces expecting blocking semantics."""

    def __init__(self):
        self._q = _thread_queue.Queue()

    def put(self, item):
        self._q.put(item)

    def get(self, timeout=None):
        return self._q.get(timeout=timeout)


async def _delayed_put(item: dict, delay: float) -> None:
    global _counter
    await asyncio.sleep(delay)
    priority = PRIORITY_URGENT if item.get("priority") else PRIORITY_GENERAL
    _counter += 1
    await _get_queue().put((_heap_key(priority), _counter, item))


async def ensure_active_plugin(reason: str) -> Any:
    """Return the active engine plugin, loading the configured engine if none is.

    The engine is loaded once during startup, so a machine that chooses its engine
    afterwards has no engine at all - and that is exactly what the first-run setup
    page asks the user to do. In that state the queue answered every message with a
    log line and nothing else: no reply, no error on screen, nothing the user would
    find. Beats already self-healed this way on a timer; a person talking to Synth
    is at least as deserving, so the one-time load now happens for any message.
    """
    from core import cortex_startup

    await cortex_startup.wait()
    plugin = plugin_instance.get_plugin()
    if plugin:
        return plugin
    try:
        from core.config import get_active_cortex_engine

        engine_name = await get_active_cortex_engine(scope="base")
        await plugin_instance.load_plugin(engine_name, ensure_started=True)
        plugin = plugin_instance.get_plugin()
        if plugin:
            log_info(f"[QUEUE] Loaded engine '{engine_name}' on demand ({reason})")
        else:
            log_warning(
                f"[QUEUE] Engine '{engine_name}' was loaded but no plugin is active"
            )
        return plugin
    except Exception as exc:
        log_warning(f"[QUEUE] Could not load an engine on demand ({reason}): {exc}")
        return None


UNANSWERED_NOTICE = (
    "I cannot answer yet: no AI engine is loaded. Pick one in the Engines tab (or "
    "re-run the setup page) and say that again."
)


async def notify_unanswerable(bot, message, interface_id: str | None) -> None:
    """Say that nothing can answer, instead of leaving the user with silence.

    A dropped message is invisible from the outside: an ERROR in a log nobody reads,
    and no bubble at all in the WebUI. Best-effort - an interface that cannot deliver
    this must never break the queue.
    """
    if bot is None or not interface_id:
        return
    chat_id = getattr(message, "chat_id", None) or getattr(
        getattr(message, "chat", None), "id", None
    )
    if not chat_id:
        return
    try:
        await bot.send_message(
            {"text": UNANSWERED_NOTICE, "interface_path": f"{interface_id}/{chat_id}"},
            original_message=message,
        )
        log_info(f"[QUEUE] Reported the missing engine to {interface_id}/{chat_id}")
    except Exception as exc:
        log_warning(f"[QUEUE] Could not report the missing engine: {exc}")


async def enqueue(
    bot,
    message,
    context_memory=None,
    history_scope: str | None = None,
    priority: bool = False,
    interface_id: str = None,
    skip_mention_check: bool = False,
    original_message=None,
    response_future: asyncio.Future | None = None,
    media_future: asyncio.Future | None = None,
) -> None:
    """Enqueue a message for serialized processing with rate limiting.

    Args:
        bot: The bot instance
        message: The message to process
        context_memory: (Deprecated) Message context dict. If not provided, uses centralized context manager.
        history_scope: Optional per-message history scope ("local"|"recent"|"unified"). If None, falls back to global `UNIFIED_HISTORY` behavior.
        priority: If True, message is added to front of queue (for events)
        interface_id: The interface identifier (e.g., 'webui', 'interface_name')
        skip_mention_check: If True, skip is_message_for_bot check (for 1:1 interfaces like the HTTP API, webui)
        original_message: The original message object from the interface (for reactions)
        response_future: Optional Future that will be completed with the processing result or exception.
    """
    # Use centralized context manager if context_memory not provided
    if context_memory is None:
        # The shared context-manager dict is the global chat-history store
        # (Dict[str, deque]) and must NEVER be used as the per-turn context:
        # per-turn routing flags written into it by the pipeline (recon
        # ``agent_needed``, attachment ``attachment_paths``, ...) would persist
        # across every message and every chat. Observed live: after the first
        # agentic turn, EVERY later message — including a plain "You back to
        # normal Dee?" — classified AGENT and spawned a new task (Langfuse
        # 21:41-21:47 chain). A shallow copy keeps the history deques shared
        # while making the top-level dict turn-local.
        context_memory = dict(get_context_memory())
    # Normalise the incoming message's user fields for consistent downstream handling
    try:
        ensure_message_user_fields(message)
    except Exception:
        # Don't block enqueue if normalization fails - keep behavior safe
        log_debug("[QUEUE] Failed to normalise message.user for incoming message")

    # Default to 'local' history scope for interface-originated messages unless
    # an explicit history_scope was provided by the caller. This keeps the
    # behaviour implicit for interfaces and avoids touching all call sites.
    try:
        if history_scope is None and (
            interface_id or (bot and hasattr(bot, "get_interface_id"))
        ):
            history_scope = "local"
            log_debug(
                f"[QUEUE] Defaulted history_scope to 'local' for interface {interface_id or getattr(bot, 'get_interface_id', lambda: None)()}"
            )
    except Exception:
        pass

    message_text = getattr(message, "text", "")
    user_id = (
        getattr(message.from_user, "id", "unknown") if message.from_user else "unknown"
    )
    chat_id = getattr(message, "chat_id", "unknown")
    log_debug(
        f"[QUEUE] DEBUG: enqueue() called with interface_id='{interface_id}', skip_mention_check={skip_mention_check}, message='{message_text}', user_id={user_id}, chat_id={chat_id}"
    )
    log_debug(
        f"[QUEUE] Processing message: '{message_text}' from user {user_id} in chat {chat_id}"
    )

    # Check if message is directed to bot (skip for 1:1 interfaces like ollama, webui)
    if not skip_mention_check:
        log_debug(
            "[QUEUE] DEBUG: Checking if message is for bot - calling is_message_for_bot"
        )

        human_count = getattr(message, "human_count", None)
        if human_count is None and hasattr(message, "chat"):
            human_count = getattr(message.chat, "human_count", None)

        log_debug(
            f"[QUEUE] DEBUG: human_count={human_count}, message.chat.type={getattr(message.chat, 'type', 'unknown')}"
        )

        # Get bot username for mention detection
        bot_username = None
        try:
            if bot and hasattr(bot, "get_me"):
                bot_info = await bot.get_me()
                bot_username = bot_info.username if bot_info else None
                log_debug(f"[QUEUE] Bot username: {bot_username}")
        except Exception as e:
            log_debug(f"[QUEUE] Error getting bot username: {e}")

        directed, reason = await is_message_for_bot(
            message, bot, bot_username=bot_username, human_count=human_count
        )
        log_debug(
            f"[QUEUE] DEBUG: is_message_for_bot returned directed={directed}, reason='{reason}'"
        )

        # === CENTRALIZED ATTENTION (wake/sleep) HANDLING ===
        try:
            # Lazy import to avoid cycles
            from core.chat_attention import get_attention

            chat_scope = getattr(message, "chat_id", None)
            is_awake = get_attention(chat_scope, True)
            explicit_trigger = getattr(message, "is_explicit_trigger", False)

            if is_awake:
                if not directed:
                    # When a chat is awake, do NOT automatically treat every message as
                    # directed to the bot. Only mark as directed if the message has an
                    # explicit trigger (e.g., @mention, reply to bot, DM or the interface
                    # has explicitly flagged this message as an explicit trigger).
                    if getattr(message, "is_explicit_trigger", False):
                        directed = True
                        reason = "explicit_trigger_awake"
                # If already directed, leave intact.
            else:
                if directed and not explicit_trigger:
                    directed = False
                    reason = "asleep_state_no_trigger"
                    log_debug(
                        f"[QUEUE] Suppressed message due to Asleep state: {getattr(message, 'text', '')}"
                    )
                elif not directed and explicit_trigger:
                    directed = True
                    reason = "explicit_trigger_asleep"
        except Exception:
            # If anything goes wrong, fall back to original directed decision
            pass

        # Refresh the alias-triggered attention window (no-op unless
        # CHAT_ATTENTION_WINDOW_SECONDS > 0). Deliberately excludes private
        # chats (irrelevant there) and bot senders (peer SyntH messages must
        # never seed or extend this chat's attention window).
        if directed:
            try:
                from core.chat_attention import mark_engaged

                sender = getattr(message, "from_user", None)
                sender_is_bot = bool(getattr(sender, "is_bot", False))
                chat_type = (
                    getattr(message.chat, "type", None)
                    if hasattr(message, "chat")
                    else None
                )
                if not sender_is_bot and chat_type != "private":
                    mark_engaged(getattr(message, "chat_id", None))
            except Exception:
                pass

        if not directed:
            log_debug("[QUEUE] DEBUG: Message not directed to bot - ignoring")
            if reason == "missing_human_count":
                log_debug("[QUEUE] DEBUG: Reason: missing_human_count")
            elif reason == "multiple_humans":
                log_debug("[QUEUE] DEBUG: Reason: multiple_humans")
            else:
                log_debug(f"[QUEUE] DEBUG: Reason: {reason or 'not directed to bot'}")
            if response_future is not None and not response_future.done():
                response_future.set_result(None)
            return

        log_debug("[QUEUE] DEBUG: Message is directed to bot - continuing processing")
    else:
        log_debug(
            "[QUEUE] DEBUG: skip_mention_check=True - bypassing is_message_for_bot check (1:1 interface)"
        )
        directed = True

    # Add reaction if configured (REACT_WHEN_MENTIONED)
    try:
        emoji = get_reaction_emoji()
        log_debug(f"[QUEUE] get_reaction_emoji returned: '{emoji}'")
        log_debug(f"[QUEUE] About to check emoji: '{emoji}' (bool: {bool(emoji)})")
        if emoji and directed:
            log_debug("[QUEUE] About to get interface registry")
            interface = INTERFACE_REGISTRY.get(interface_id)
            log_debug(f"[QUEUE] Interface for {interface_id}: {interface}")
            log_debug(f"[QUEUE] Interface type: {type(interface)}")
            log_debug(f"[QUEUE] original_message is None: {original_message is None}")
            if interface:
                log_debug(
                    f"[QUEUE] Adding reaction '{emoji}' via interface {interface_id}"
                )
                await react_when_mentioned(
                    interface, original_message or message, emoji
                )
            else:
                log_warning(f"[QUEUE] No interface found for {interface_id}")
        else:
            log_debug("[QUEUE] No reaction emoji configured or not directed")
    except Exception as e:
        log_error(f"[QUEUE] Error adding reaction: {e}")
        log_debug(f"[QUEUE] Reaction traceback: {traceback.format_exc()}")

    # Check if user is blocked (but allow trainers)
    user_id = message.from_user.id if message.from_user else 0
    registry = get_interface_registry()
    is_trainer = registry.is_trainer(interface_id, user_id) if interface_id else False

    log_debug(
        f"[QUEUE] DEBUG: Checking blocklist - user_id={user_id}, interface_id='{interface_id}', is_trainer={is_trainer}"
    )

    if not is_trainer and await is_user_blocked(user_id):
        log_debug(f"[QUEUE] DEBUG: User {user_id} is blocked - ignoring message")
        if response_future is not None and not response_future.done():
            response_future.set_result(None)
        return

    log_debug(
        f"[QUEUE] DEBUG: User {user_id} is not blocked or is trainer, continuing processing"
    )

    # Bot ward: a private chat with a bot account must not turn into an endless
    # exchange. Messages from a bot rank below ordinary chat, and once the bot has
    # sent too many in a short while the conversation is paused: its messages stay
    # in the chat history (the interface stored them already) but start no turn.
    ward_verdict = await bot_ward.check_inbound(
        bot_ward.path_for(message, interface_id), message
    )
    if ward_verdict.action == bot_ward.HISTORY_ONLY:
        log_info(
            f"[QUEUE] Bot ward: message from {user_id} kept as history only "
            f"({ward_verdict.reason})"
        )
        if response_future is not None and not response_future.done():
            response_future.set_result(None)
        return

    plugin = await ensure_active_plugin("incoming message")
    if not plugin:
        log_error(
            "[QUEUE] No active plugin: nothing can answer this message. "
            "No usable engine is configured, or the configured one could not load."
        )
        await notify_unanswerable(bot, message, interface_id)
        if response_future is not None and not response_future.done():
            response_future.set_result(None)
        return

    try:
        max_messages, window_seconds, trainer_fraction = plugin.get_rate_limit()
    except Exception as e:  # pragma: no cover - plugin may misbehave
        log_error(f"[QUEUE] Error obtaining rate limit: {repr(e)}", e)
        max_messages, window_seconds, trainer_fraction = float("inf"), 1, 1.0

    chat_id = message.chat_id
    llm_name = plugin.__class__.__module__.split(".")[-1]

    if (
        not is_trainer
        and user_id not in (0, -1)
        and not rate_limit.is_allowed(
            llm_name,
            user_id,
            interface_id or "unknown",
            max_messages,
            window_seconds,
            trainer_fraction,
            consume=False,
        )
    ):
        delay = 300
        log_debug(
            f"[RATE LIMIT] Delaying user {user_id} by {delay} seconds (quota exceeded)"
        )
        item = {
            "bot": bot,
            "message": message,
            "chat_id": chat_id,
            "timestamp": time.time(),
            "context": context_memory,
            "priority": priority,
        }
        asyncio.create_task(_delayed_put(item, delay))
        return

    log_debug("[QUEUE] Rate limit check passed - continuing to enqueue message")

    async def _broadcast_global_animation_state(state: str) -> None:
        """Best-effort global animation state update (broadcast to all WebUI clients).

        Interfaces can disable this by setting `core_animation_broadcast=False` in the
        context dict passed to enqueue.
        """
        try:
            context_obj = context_memory
            if (
                isinstance(context_obj, dict)
                and context_obj.get("core_animation_broadcast") is False
            ):
                return
        except Exception:
            pass

        try:
            from core.persona_manager import get_persona_manager

            pm = get_persona_manager()
            if pm:
                await pm.set_animation_state(state, session_id=None)
        except Exception as anim_exc:
            log_debug(
                f"[QUEUE] Failed to broadcast animation state '{state}': {anim_exc}"
            )

    def _resolve_message_animation_state(event: str) -> str:
        """Resolve animation state for message lifecycle events.

        Currently used for `event='received'` (default: 'think').
        Override priority:
        1) context keys: `message_animation_state_received` / `animation_state_on_message_received`
        2) interface duck-typed method: `get_animation_state_for_message_event(...)`
        3) default
        """
        default_state = "think" if event == "received" else "think"

        context_obj = context_memory
        if isinstance(context_obj, dict):
            if event == "received":
                for k in (
                    "message_animation_state_received",
                    "animation_state_on_message_received",
                ):
                    v = context_obj.get(k)
                    if isinstance(v, str) and v.strip():
                        return v.strip()

        iface = None
        try:
            iface = INTERFACE_REGISTRY.get(interface_id) if interface_id else None
        except Exception:
            iface = None

        try:
            if iface is not None:
                fn = getattr(iface, "get_animation_state_for_message_event", None)
                if callable(fn):
                    v = fn(
                        event=event,
                        interface_id=interface_id,
                        context=context_obj,
                        message=message,
                        original_message=original_message,
                    )
                    if isinstance(v, str) and v.strip():
                        return v.strip()
        except Exception:
            pass

        return default_state

    # Per piano: appena il messaggio viene accettato per processing, entra in THINK.
    await _broadcast_global_animation_state(
        _resolve_message_animation_state("received")
    )

    # Last-active tracking is handled centrally by
    # ``core.interface_paths.touch_interface_path`` from the chat-context and
    # outbound message paths, so no explicit per-enqueue tracking is needed.

    # Extract thread_id - unified field name, check both the platform's and generic names
    thread_attrs = [attr for attr in dir(message) if "thread" in attr.lower()]
    log_debug(f"[QUEUE] Available thread attributes in message: {thread_attrs}")

    # Check for thread_id, but also check message_thread_id (a platform's native field)
    # Note: DO NOT set message.thread_id - Message objects are immutable
    thread_id_val = getattr(message, "thread_id", None)
    if thread_id_val is None:
        thread_id_val = getattr(message, "message_thread_id", None)

    log_debug(f"[QUEUE] thread_id extracted: {thread_id_val}")

    thread_id = thread_id_val
    interface = (
        interface_id
        if interface_id
        else (
            bot.get_interface_id()
            if bot and hasattr(bot, "get_interface_id")
            else bot.__class__.__name__
            if bot
            else None
        )
    )

    # Resolve chat and thread names automatically
    chat_name = None
    message_thread_name = None
    try:
        resolver = get_name_resolver(interface)
        if resolver:
            log_debug(f"[QUEUE] Resolving names for chat {chat_id}, thread {thread_id}")
            names = await resolver(chat_id, thread_id, bot)
            if names:
                chat_name = names.get("chat_name")
                message_thread_name = names.get("message_thread_name")
                log_debug(
                    f"[QUEUE] Resolved names: chat='{chat_name}', thread='{message_thread_name}'"
                )
            else:
                log_debug("[QUEUE] Resolver returned no names")
        else:
            log_debug(f"[QUEUE] No name resolver for interface '{interface}'")
    except Exception as e:
        log_warning(f"[QUEUE] Failed to resolve chat/thread names: {e}")

    item = {
        "bot": bot,
        "message": message,
        "chat_id": chat_id,
        "thread_id": thread_id,
        "interface": interface,
        "interface_path": getattr(message, "interface_path", None),
        "chat_name": chat_name,
        "message_thread_name": message_thread_name,
        "timestamp": time.time(),
        "context": context_memory,
        "priority": priority,
        "history_scope": history_scope,
        "response_future": response_future,
        "media_future": media_future,
        # Opt-out of queue coalescing. A message flagged ``_no_compact`` (e.g. a
        # salient in-world player chat directly addressing Synth) must run as its
        # own turn — never merged with autonomous perceptions/will-beat prompts
        # that share the same ``chat_id`` — so its text stays the primary
        # ``original_user_message`` and gets a direct reply. Structural flag set
        # by the originating interface; defaults to False for every other path.
        "no_compact": bool(getattr(message, "_no_compact", False)),
        # Structural marker: a real in-world player chat directly addressing
        # Synth (set by the vessel interface). Used below to rank it above
        # Synth's own autonomous vessel perceptions and to prune stale ones.
        "vessel_player_chat": bool(getattr(message, "_vessel_player_chat", False)),
        # Structural marker: a Vessel "pause & reflect on my goal" turn (set by
        # the vessel interface when Synth stops to author/expand its goal). Used
        # below to rank it at PRIORITY_REFLECTION — ahead of ordinary in-world
        # player chat but below any real emergency/urgent notification — and to
        # prune stale autonomous beats so the reflection turn runs unobstructed.
        "vessel_reflection": bool(getattr(message, "_vessel_reflection", False)),
        # Structural marker: a Vessel post-damage appraisal turn (set by the
        # vessel interface right after Synth took damage). Ranked at
        # PRIORITY_URGENT so the "I was just hurt — what do I do?" cognition turn
        # jumps ahead of ordinary autonomous play and in-world chat; the fast
        # survival reflex already reacted mechanically, this is the deliberate
        # combat/social appraisal on top. Prunes stale autonomous beats too.
        "vessel_appraisal": bool(getattr(message, "_vessel_appraisal", False)),
        # Structural marker: the rift idle beat (set by the vessel interface for
        # ``event_type == "idle_beat"``). Ranked at the same band as human chat
        # (GENERAL) so it alternates with other chats in FIFO order instead of
        # starving behind it.
        "vessel_idle_beat": bool(getattr(message, "_vessel_idle_beat", False)),
        # Structural marker: this turn belongs to a live audio/video call (set by
        # ``core.call_manager.CallManager.mark_turn``). Ranked at PRIORITY_CALL —
        # above every chat band, below rift/vessel reflection and urgent items.
        "call": bool(getattr(message, "_call", False)),
        # The call this turn belongs to (set by ``CallManager.mark_turn``); lets the
        # queue recognise a follow-up utterance of the same call (see
        # ``_interrupt_young_call_turn``).
        "call_id": (
            getattr(message, "call_id", None)
            if getattr(message, "_call", False)
            else None
        ),
    }

    global _counter

    # === Priority assignment (numeric 0–12 scale, higher = more urgent) ===
    # A pure, unconditional ranking based only on the message's structural
    # origin — never on message text (project rule: no keyword/trigger-word
    # logic) and never conditional on whether a Vessel session is active. There
    # is NO de-prioritisation: ordinary chat is never demoted because Synth
    # happens to be embodied in a world. The bands, from most to least urgent:
    #   * priority=True (scheduled events / urgent notifications) → URGENT.
    #   * A live-call turn (structural ``call`` flag, set by the call manager)
    #     → CALL: a person waiting in real time, above every chat band but below
    #     a rift/vessel reflection and urgent items.
    #   * A real in-world player chat (structural ``vessel_player_chat`` flag,
    #     set by the vessel interface from event kind + actor) → HIGH: it is a
    #     human speaking directly, so it ranks above ordinary chat and above
    #     Synth's own autonomous perceptions.
    #   * The trainer (TRAINER_CHAT_ID) → TRAINER: always reaches Synth promptly.
    #   * Synth's own autonomous vessel perceptions/will-beats → AMBIENT: below
    #     every human, so a person is always answered before background play.
    #   * Everything else (ordinary user chat) → GENERAL.
    # Fully guarded + lazily imported so removing the Vessel plugin, or any
    # failure, leaves enqueue behaviour unchanged.
    if priority:
        priority_val = PRIORITY_URGENT
    elif interface == "vessel" and item.get("vessel_appraisal"):
        # Synth just took damage. The fast survival reflex already reacted; this
        # is the deliberate appraisal turn ("I was hurt — fight smart, disengage,
        # or respond socially if a person struck me?"). Rank it URGENT so it is
        # consumed ahead of ordinary autonomous play and in-world chat, and prune
        # the older autonomous beats for this world so it runs unobstructed
        # (structural + world scope, guarded; player chats and ``no_compact``
        # items are preserved).
        priority_val = PRIORITY_URGENT
        try:
            _supersede_pending_vessel_beats(chat_id)
        except Exception as _apr_exc:  # pragma: no cover - defensive
            log_debug(f"[QUEUE] Vessel appraisal prune skipped: {_apr_exc}")
    elif interface == "vessel" and item.get("vessel_reflection"):
        # Synth deliberately stopped to think about its goal. This ranks ABOVE
        # ordinary in-world player chat (HIGH) yet below any urgent/emergency
        # notification, so the reflection turn is the next thing consumed. Prune
        # the older autonomous beats already queued for this world so the
        # reflection turn is not coalesced with — or delayed behind — stale
        # will/action beats (structural + world scope, guarded; player chats and
        # ``no_compact`` items are preserved).
        priority_val = PRIORITY_REFLECTION
        try:
            _supersede_pending_vessel_beats(chat_id)
        except Exception as _ref_exc:  # pragma: no cover - defensive
            log_debug(f"[QUEUE] Vessel reflection prune skipped: {_ref_exc}")
    elif item.get("call"):
        # A person is talking to Synth in a live call and is waiting in real
        # time: rank above every chat band (and exempt from the bot-ward demotion
        # below, which only touches the ordinary-chat branch). Structural flag,
        # never message text.
        priority_val = PRIORITY_CALL
    elif interface == "vessel" and item.get("vessel_player_chat"):
        # A human speaking in-world. Prune stale autonomous perceptions for the
        # same world so the player is answered promptly (structural, guarded).
        priority_val = PRIORITY_HIGH
        try:
            _drop_stale_vessel_perceptions(chat_id)
        except Exception as _prune_exc:  # pragma: no cover - defensive
            log_debug(f"[QUEUE] Vessel perception prune skipped: {_prune_exc}")
    elif interface == "vessel" and item.get("vessel_idle_beat"):
        # Rift idle beat (RetroXR "person in a room"). Same band as ordinary chat
        # so the two alternate FIFO; a fresh beat still supersedes stale queued
        # beats for this world so they cannot pile up.
        priority_val = PRIORITY_GENERAL
        try:
            _supersede_pending_vessel_beats(chat_id)
        except Exception as _idle_exc:  # pragma: no cover - defensive
            log_debug(f"[QUEUE] Vessel idle-beat supersede skipped: {_idle_exc}")
    elif interface == "vessel":
        # Synth's own autonomous perception/will-beat: ranked BELOW any human
        # chat. A fresh beat supersedes older queued ones for the same world so
        # they are not coalesced into one turn with N identical prompts.
        priority_val = PRIORITY_AMBIENT
        try:
            _supersede_pending_vessel_beats(chat_id)
        except Exception as _sup_exc:  # pragma: no cover - defensive
            log_debug(f"[QUEUE] Vessel beat supersede skipped: {_sup_exc}")
    else:
        priority_val = PRIORITY_GENERAL
        try:
            from core.config import config_registry

            trainer_path = str(
                config_registry.get_value("TRAINER_CHAT_ID", "") or ""
            ).strip()
            msg_path = getattr(message, "interface_path", None) or ""
            if trainer_path and str(msg_path) == trainer_path:
                priority_val = PRIORITY_TRAINER
        except Exception as exc:  # pragma: no cover - defensive
            log_debug(f"[QUEUE] Trainer priority lookup skipped: {exc}")
        if ward_verdict.priority_drop and priority_val == PRIORITY_GENERAL:
            # A bot's message: processed after the people waiting (bot ward).
            priority_val = PRIORITY_GENERAL - ward_verdict.priority_drop

    if item.get("call_id"):
        _interrupt_young_call_turn(item["call_id"])

    # Same chat already waiting in the queue: fold this message into that element
    # (one turn for all of them) instead of paying a whole turn per message.
    if _try_coalesce_pending(item, priority_val):
        return

    _counter += 1
    await _get_queue().put((_heap_key(priority_val), _counter, item))
    log_debug(f"[QUEUE] Message successfully put in queue with priority {priority_val}")

    if priority:
        log_debug(
            f"[QUEUE] High-priority message enqueued from {interface} chat {chat_id}"
            f" thread {thread_id} by user {user_id}"
        )
    else:
        log_debug(
            f"[QUEUE] Regular message enqueued from {interface} chat {chat_id}"
            f" thread {thread_id} by user {user_id}"
        )


async def enqueue_and_wait(
    bot,
    message,
    context_memory=None,
    history_scope: str | None = None,
    priority: bool = False,
    interface_id: str = None,
    skip_mention_check: bool = False,
    original_message=None,
    timeout: float | None = None,
):
    """Enqueue a message and wait for its processing result.

    This is useful for HTTP-like interfaces that need an immediate response
    from the core pipeline instead of purely asynchronous queue delivery.
    """
    loop = asyncio.get_running_loop()
    response_future = loop.create_future()
    await enqueue(
        bot=bot,
        message=message,
        context_memory=context_memory,
        history_scope=history_scope,
        priority=priority,
        interface_id=interface_id,
        skip_mention_check=skip_mention_check,
        original_message=original_message,
        response_future=response_future,
    )
    if timeout is not None:
        return await asyncio.wait_for(response_future, timeout=timeout)
    return await response_future


async def enqueue_low_priority(
    bot,
    message,
    context_memory=None,
    history_scope: str | None = None,
    interface_id: str = None,
    original_message=None,
    priority: int = PRIORITY_LOW,
) -> None:
    """Enqueue a low/background-priority message into the global queue.

    This is a convenience wrapper for plugins that want to submit background
    messages at a specific priority band. By default items are pushed at
    PRIORITY_LOW; callers that need a different band (e.g. time-bound extension commentary at
    PRIORITY_ELEVATED, G.R.I.L.L.O. beats at PRIORITY_BACKGROUND, or calendar
    reminders at PRIORITY_URGENT) pass an explicit ``priority``.

    Items at or below PRIORITY_BACKGROUND_THRESHOLD are treated as non-blocking
    background work by the consumer loop; items above it are awaited normally
    and will block the consumer until they complete.

    Args:
        history_scope: Optional per-message history scope propagated to the consumer/prompt builder.
        priority: Semantic priority band (default PRIORITY_LOW).  Use the named
                  ``PRIORITY_*`` constants.
    """
    if context_memory is None:
        # The shared context-manager dict is the global chat-history store
        # (Dict[str, deque]) and must NEVER be used as the per-turn context:
        # per-turn routing flags written into it by the pipeline (recon
        # ``agent_needed``, attachment ``attachment_paths``, ...) would persist
        # across every message and every chat. Observed live: after the first
        # agentic turn, EVERY later message — including a plain "You back to
        # normal Dee?" — classified AGENT and spawned a new task (Langfuse
        # 21:41-21:47 chain). A shallow copy keeps the history deques shared
        # while making the top-level dict turn-local.
        context_memory = dict(get_context_memory())

    # Ensure message fields exist before queueing
    try:
        ensure_message_user_fields(message)
    except Exception:
        log_debug("[QUEUE] Failed to normalise message.user for enqueue_low_priority")

    # Default history_scope for interface-originated low-priority messages as well
    try:
        if history_scope is None and interface_id:
            history_scope = "local"
            log_debug(
                f"[QUEUE] Defaulted history_scope to 'local' for low-priority interface {interface_id}"
            )
    except Exception:
        pass

    chat_id = getattr(message, "chat_id", "unknown")
    thread_id = getattr(message, "thread_id", None) or getattr(
        message, "message_thread_id", None
    )

    # Resolve chat name if possible - best effort
    chat_name = None
    message_thread_name = None
    try:
        resolver = get_name_resolver(interface_id)
        if resolver:
            names = await resolver(chat_id, thread_id, bot)
            if names:
                chat_name = names.get("chat_name")
                message_thread_name = names.get("message_thread_name")
    except Exception:
        pass

    item = {
        "bot": bot,
        "message": message,
        "chat_id": chat_id,
        "thread_id": thread_id,
        "interface": interface_id
        or (
            bot.get_interface_id() if bot and hasattr(bot, "get_interface_id") else None
        ),
        "chat_name": chat_name,
        "message_thread_name": message_thread_name,
        "timestamp": time.time(),
        "context": context_memory,
        "priority": False,
        "history_scope": history_scope,
    }

    global _counter
    _counter += 1
    await _get_queue().put((_heap_key(priority), _counter, item))
    log_debug(
        f"[QUEUE] enqueue_low_priority: {priority_label(priority)} "
        f"from {item['interface']} chat {chat_id} thread {thread_id}"
    )


# -- young call turns ---------------------------------------------------------
# On a call people speak in pieces: the first words often arrive before the thought is
# finished and the rest follows seconds later. While a call turn is still *young* (its
# generation just started, nothing has been said back yet) a further utterance of the SAME
# call cancels it and puts it back in the queue, where the queue's normal coalescing joins
# both utterances into the one turn that is answered. An older turn is left to finish: the
# SyntH is already replying and the new utterance is simply the next turn.
register_exposed_var(
    "CALL_TURN_INTERRUPT_WINDOW_SEC",
    label="Call Turn Interrupt Window (s)",
    default=8.0,
    value_type=float,
    ui_type="number",
    description=(
        "A call turn younger than this many seconds is cancelled and merged with the "
        "next thing the caller says in the same call. 0 disables the interruption."
    ),
    scope="core",
    component="call_manager",
    advanced=True,
)


@dataclass(slots=True)
class _CallTurn:
    call_id: str
    task: asyncio.Task
    item: dict
    priority: int
    started: float
    cancellable: bool
    interrupted: bool = False


_active_call_turn: _CallTurn | None = None


def _register_call_turn(
    item: dict, task: asyncio.Task, priority: int, cancellable: bool
) -> None:
    """Remember the call turn being generated, so a follow-up can interrupt it."""
    global _active_call_turn
    call_id = item.get("call_id")
    _active_call_turn = (
        _CallTurn(str(call_id), task, item, priority, time.monotonic(), cancellable)
        if call_id
        else None
    )


def _clear_call_turn(task: asyncio.Task | None = None) -> None:
    global _active_call_turn
    if task is None or (_active_call_turn and _active_call_turn.task is task):
        _active_call_turn = None


def _call_turn_interrupted(task: asyncio.Task) -> bool:
    """True when ``task`` was cancelled on purpose by :func:`_interrupt_young_call_turn`."""
    return bool(
        _active_call_turn
        and _active_call_turn.task is task
        and _active_call_turn.interrupted
    )


def _interrupt_young_call_turn(call_id: str | None) -> bool:
    """Cancel the in-flight turn of ``call_id`` if it is still young. True if cancelled."""
    entry = _active_call_turn
    if not call_id or entry is None or entry.call_id != str(call_id):
        return False
    if entry.interrupted or entry.task.done() or not entry.cancellable:
        return False
    try:
        from core.config_manager import config_registry

        window = float(
            config_registry.get_value(
                "CALL_TURN_INTERRUPT_WINDOW_SEC",
                8.0,
                value_type=float,
                component="call_manager",
            )
        )
    except (TypeError, ValueError):
        window = 8.0
    age = time.monotonic() - entry.started
    if window <= 0 or age > window:
        return False
    entry.interrupted = True
    entry.task.cancel()
    log_info(
        f"[QUEUE] Call {call_id}: new utterance {age:.1f}s into the previous turn — "
        "interrupting it so both are answered together"
    )
    return True


async def _requeue_interrupted(item: dict, priority: int) -> None:
    """Put an interrupted call turn back; coalescing joins it with the new utterance."""
    global _counter
    _counter += 1
    await _get_queue().put((_heap_key(priority), _counter, item))


#: Structural turn flags a coalesced message must keep. They are set by the
#: originating interface (``core.call_manager.CallManager.mark_turn`` for a call turn) and
#: read downstream: the queue ranks on ``_call``; the context carries ``request_tts`` /
#: ``is_voice_input`` to the reply path, which is what makes a call turn answered by voice.
_CARRIED_TURN_FLAGS: tuple[str, ...] = (
    "_call",
    "call_id",
    "request_tts",
    "is_voice_input",
    "interface_path",
    # Who a forwarded message came from: a merged turn must not lose it.
    "forward_origin",
    # A merged vessel player chat must stay a direct address to the SyntH.
    "_vessel_player_chat",
    "_no_compact",
    "voice_channel_id",
)


def _carry_turn_flags(merged: Any, batch: list) -> Any:
    """Copy the structural turn flags of the coalesced ``batch`` onto ``merged``.

    A merged message is a new object built from text only. Without this a call turn that
    was queued behind another one lost its call/voice flags when the two were coalesced,
    so its reply came back as text and the avatar went to WRITE instead of staying in THINK.
    A flag is kept when ANY message of the batch carries it; the latest screen-share
    attachment wins.
    """
    for name in _CARRIED_TURN_FLAGS:
        for entry in batch:
            value = getattr(entry.get("message"), name, None)
            if value:
                setattr(merged, name, value)
    attachments = None
    for entry in batch:
        found = getattr(entry.get("message"), "attachments", None)
        if found:
            attachments = found
    if attachments:
        merged.attachments = attachments
    return merged


async def compact_similar_messages(first: dict, limit: int = 5) -> list:
    """Collect already-queued messages from same chat/thread/interface."""
    batch = [first]
    chat_id = first["chat_id"]
    thread_id = first.get("thread_id")
    interface = first.get("interface")
    ts = first["timestamp"]

    # A ``no_compact`` base must never absorb other queued messages: it is a
    # direct address (e.g. an in-world player chat mentioning Synth) that has to
    # run as its own turn so its text remains the primary user message and earns
    # a reply — instead of being blended into a pile of autonomous perceptions
    # (sightings / will-beat prompts) that share the same ``chat_id``.
    if first.get("no_compact"):
        return batch

    seen_ids = set()
    first_msg = first.get("message")
    if first_msg:
        mid = getattr(first_msg, "message_id", None)
        if mid:
            seen_ids.add(mid)

    queue_items = list(_get_queue()._queue)
    dirty = False
    for item_tuple in queue_items:
        if len(batch) >= limit:
            break
        if len(item_tuple) == 3:
            prio, counter, item = item_tuple
        else:
            prio, item = item_tuple
        # Never absorb a ``no_compact`` item into another base — it must run as
        # its own standalone turn (a direct address that needs its own reply).
        if item.get("no_compact"):
            continue
        if (
            item["chat_id"] == chat_id
            and item.get("thread_id") == thread_id
            and item.get("interface") == interface
            and item["timestamp"] - ts <= 600
        ):
            msg = item.get("message")
            if msg:
                mid = getattr(msg, "message_id", None)
                if mid and mid in seen_ids:
                    try:
                        _get_queue()._queue.remove(item_tuple)
                        dirty = True
                    except ValueError:
                        pass
                    log_debug(f"[COMPACT] Removed duplicate message {mid} from queue")
                    continue
                if mid:
                    seen_ids.add(mid)
            try:
                _get_queue()._queue.remove(item_tuple)
                dirty = True
                batch.append(item)
            except ValueError:
                pass

    if dirty:
        heapq.heapify(_get_queue()._queue)

    batch.sort(key=lambda x: x["timestamp"])

    if len(batch) > 1:
        log_debug(f"[COMPACT] Compacted {len(batch)} messages from chat {chat_id}")

    return batch


def _flatten_absorbed(bases: list) -> list:
    """Expand each base element with the messages merged into it, oldest first."""
    flat: list = []
    for base in bases:
        flat.append(base)
        flat.extend(base.pop("absorbed", None) or [])
    flat.sort(key=lambda entry: entry["timestamp"])
    return flat


def _build_merged_message(batch: list, base: Any) -> Any:
    """Build the single message a coalesced ``batch`` is answered with.

    One line per message, prefixed with its sender when it has one. When no message
    of the batch has a ``from_user`` (vessel chat already carries the speaker in its
    text) the merged one has none either, so the prompt layer does not prepend a
    second, bogus "group" speaker.
    """
    lines = []
    has_user = False
    for b in batch:
        msg = b.get("message")
        if not (msg and getattr(msg, "text", None)):
            continue
        user = getattr(msg, "from_user", None)
        if user:
            has_user = True
            # Prefer @username if present, otherwise prefer full_name
            from core.user_utils import get_user_display_name, get_user_usertag

            if getattr(user, "username", None):
                name = get_user_usertag(user)
            elif getattr(user, "full_name", None):
                name = get_user_display_name(user)
            else:
                name = f"user_{get_user_display_name(user)}"
            lines.append(f"{name}: {msg.text}")
        else:
            lines.append(msg.text)
    merged = SimpleNamespace(
        chat_id=getattr(base, "chat_id", None),
        message_id=getattr(base, "message_id", None),
        text="\n".join(lines),
        from_user=(
            SimpleNamespace(id=0, username="group", full_name="group")
            if has_user
            else None
        ),
        date=getattr(base, "date", datetime.utcnow()),
        thread_id=getattr(base, "thread_id", None),
        chat=getattr(base, "chat", None),
        reply_to_message=getattr(base, "reply_to_message", None),
    )
    return _carry_turn_flags(merged, batch)


async def _consumer_loop() -> None:
    """Continuously process queued messages one at a time."""
    log_info("[QUEUE] Consumer loop started")
    while True:
        try:
            heap_key, counter, item = await _get_queue().get()
            # Recover the semantic priority (higher = more urgent) from the
            # negated min-heap key pushed by every enqueue path via _heap_key.
            priority = -int(heap_key)
            log_debug(
                f"[QUEUE] Dequeued message from chat {item.get('chat_id')} (priority={priority}, counter={counter})"
            )

            # If this item carries a media_future, media processing (Auris/Iris/download)
            # is still in progress in handle_media_live. Block here until it resolves so
            # the consumer slot stays occupied by this user-facing item and no
            # background (Grillo) item can be extracted and started concurrently.
            _media_future: asyncio.Future | None = item.get("media_future")
            if _media_future is not None:
                try:
                    _resolved_msg = await asyncio.wait_for(_media_future, timeout=120.0)
                    item["message"] = _resolved_msg
                except asyncio.TimeoutError:
                    log_warning(
                        f"[QUEUE] media_future timed out (120 s) for chat {item.get('chat_id')}; discarding item"
                    )
                    continue
                except asyncio.CancelledError:
                    log_warning(
                        f"[QUEUE] media_future was cancelled for chat {item.get('chat_id')}; discarding item"
                    )
                    continue
                except Exception as _mf_exc:
                    log_warning(
                        f"[QUEUE] media_future raised {_mf_exc!r} for chat {item.get('chat_id')}; discarding item"
                    )
                    continue

            async with _get_lock():
                bases = await compact_similar_messages(item)
                final = bases[0]
                # Elements merged at enqueue time (see ``_try_coalesce_pending``)
                # join the batch here, so one turn answers all of them.
                batch = _flatten_absorbed(bases)
                if len(batch) > 1 and final.get("message"):
                    final["message"] = _build_merged_message(batch, final["message"])
                    final["merged_count"] = len(batch)
                    for entry in reversed(batch):
                        if entry.get("context") is not None:
                            final["context"] = entry["context"]
                            break
                log_debug(
                    f"[QUEUE] Processing message from chat {final.get('chat_id')}"
                )

            plugin = await ensure_active_plugin("queued message")
            if not plugin:
                log_error(
                    "[QUEUE] No active plugin when dispatching: nothing can answer "
                    "this message, because no usable engine is configured"
                )
                continue

            try:
                max_messages, window_seconds, trainer_fraction = plugin.get_rate_limit()
            except Exception as e:  # pragma: no cover - plugin may misbehave
                log_error(f"[QUEUE] Error obtaining rate limit: {repr(e)}", e)
                max_messages, window_seconds, trainer_fraction = float("inf"), 1, 1.0

            user_msg = final.get("message")
            user_id = (
                user_msg.from_user.id
                if user_msg is not None and getattr(user_msg, "from_user", None)
                else 0
            )
            llm_name = plugin.__class__.__module__.split(".")[-1]

            # Check if user is trainer for this interface.
            # NOTE: interface_id lives on the queue item (final["interface"]),
            # NOT on the message object itself.
            registry = get_interface_registry()
            interface_id = final.get("interface") or getattr(
                user_msg, "interface_id", "unknown"
            )
            is_trainer = registry.is_trainer(interface_id, user_id)

            if not is_trainer and not rate_limit.is_allowed(
                llm_name,
                user_id,
                interface_id,
                max_messages,
                window_seconds,
                trainer_fraction,
                consume=True,
            ):
                delay = 300
                log_debug(
                    f"[RATE LIMIT] Delaying user {user_id} by {delay} seconds (quota exceeded)"
                )
                asyncio.create_task(_delayed_put(final, delay))
                continue

            # Tell the supervisor watchdog which item is in flight: a stalled
            # generation is otherwise invisible while it happens.
            _note_item_in_flight(final, priority)

            try:
                # Get timeout configuration from message_chain module
                from core.message_chain import RESPONSE_TIMEOUT

                timeout_seconds = (
                    int(RESPONSE_TIMEOUT) if RESPONSE_TIMEOUT else 300
                )  # default bump from 240 to 300s

                # Check if this is an event prompt
                if "event_prompt" in final:
                    # Create a mock message object with event_id for events
                    mock_message = SimpleNamespace()
                    mock_message.event_id = final["context"].get("event_id")
                    mock_message.chat_id = "TARDIS/system/events"
                    mock_message.message_id = f"event_{mock_message.event_id}"

                    # Deliver the structured event prompt using the standard pipeline with timeout
                    try:
                        # Set session meta 'processing' True for this chat
                        try:
                            # Ensure interface_path is defined for events so session meta can be set
                            # derive interface_path from explicit field or bot class name
                            interface_path = final.get("interface") or (
                                final.get("bot").__class__.__name__
                                if final.get("bot")
                                else "unknown"
                            )
                            existing_meta = (
                                await get_session_meta_fn(interface_path) or {}
                            )
                            existing_meta["processing"] = True
                            await set_session_meta_fn(interface_path, existing_meta)
                        except Exception as sm_e:
                            log_debug(
                                f"[QUEUE] Failed to set processing session meta: {sm_e}"
                            )
                        await asyncio.wait_for(
                            plugin_instance.handle_incoming_message(
                                final["bot"],
                                mock_message,
                                final["event_prompt"],
                                final.get("interface"),
                            ),
                            timeout=timeout_seconds,
                        )
                    except asyncio.TimeoutError:
                        log_error(
                            f"[QUEUE] Event processing timed out after {timeout_seconds}s for event {mock_message.event_id}"
                        )
                        # Event timeout - message_chain will have already sent fallback if needed
                else:
                    # Build interface_path and add to context for prompt_engine to use
                    chat_id = final.get("chat_id")
                    thread_id = final.get("thread_id")
                    interface_id = final.get("interface", "unknown")

                    # Create interface_path and add to context
                    from core.interface_path_utils import build_interface_path

                    interface_path = final.get("interface_path") or getattr(
                        final.get("message"), "interface_path", None
                    )
                    if not interface_path:
                        interface_path = build_interface_path(
                            interface_id,
                            str(chat_id),
                            str(thread_id) if thread_id else None,
                        )

                    # Add interface_path to context dict so prompt_engine can access it
                    context = final.get("context", {})
                    if isinstance(context, dict):
                        if not context.get("activity_log_id"):
                            recovered_activity_log_id = _extract_grillo_activity_log_id(
                                final.get("message")
                            )
                            if recovered_activity_log_id is not None:
                                context["activity_log_id"] = recovered_activity_log_id
                                context["grillo_activity_log_id"] = (
                                    recovered_activity_log_id
                                )
                        context["interface_path"] = interface_path
                        context["thread_id"] = thread_id
                        # Propagate trainer flag so plugin_instance can route
                        # to TRAINER_CORTEX when a scope override is configured.
                        context["is_trainer"] = is_trainer
                        # Chat/thread names resolved at enqueue time, for the prompt
                        # ("current_chat"). Written even when empty so a previous
                        # chat's name never lingers on a reused context.
                        context["chat_name"] = final.get("chat_name")
                        context["thread_name"] = final.get("message_thread_name")
                        # Propagate voice input flag from interface (used by message_chain TTS auto-inject)
                        # We explicitly write *both* True and False so that stale values
                        # from a previous message do not linger.  Previously we only
                        # set the flag when it was True which meant a voice message
                        # could taint the context for all subsequent text replies,
                        # leading the bot to auto-send audio even when the new
                        # incoming message was plain text.  See issue described by
                        # user: "se il messaggio entrante non è un audio il synth
                        # non dovrebbe rispondere con un audio".  Clearing the key
                        # prevents unexpected audio responses.
                        _queued_msg = final.get("message")
                        if getattr(_queued_msg, "is_voice_input", False):
                            context["is_voice_input"] = True
                            # For voice-originated input there is no textual
                            # "writing" phase — the reply is spoken. Keep the
                            # avatar in THINK during generation instead of
                            # switching to WRITE (transcription is not a write).
                            context.setdefault(
                                "animation_state_on_generation_start", "think"
                            )
                        else:
                            # remove stale flag if present
                            context.pop("is_voice_input", None)
                            context.pop("animation_state_on_generation_start", None)

                        # Propagate explicit request_tts flag (e.g. from handle_media_live wrap)
                        if getattr(_queued_msg, "request_tts", False):
                            context["request_tts"] = True
                        else:
                            context.pop("request_tts", None)

                        # A live call: say so in the context (the prompt tells the model
                        # it is on a call) and keep the avatar in THINK while the reply is
                        # spoken. Written or cleared every turn so a call never lingers.
                        _call_info = None
                        if getattr(_queued_msg, "_call", False):
                            from core.call_manager import get_call_manager

                            _call_info = get_call_manager().turn_context(
                                getattr(_queued_msg, "call_id", None)
                            )
                        if _call_info:
                            context["call"] = _call_info
                            context["request_tts"] = True
                            context["is_voice_input"] = True
                            context.setdefault(
                                "animation_state_on_generation_start", "think"
                            )
                        else:
                            context.pop("call", None)

                        # Propagate voice channel presence so the prompt engine can
                        # inform the LLM that the sender is in a voice channel — this
                        # lets the model decide to join it (the interface's own join action).
                        _vc_id = getattr(_queued_msg, "voice_channel_id", None)
                        if _vc_id:
                            context["voice_channel_id"] = str(_vc_id)
                        else:
                            context.pop("voice_channel_id", None)

                        # Propagate quoted-reply context (2026-08-21): what earlier
                        # message the user is replying to. Reaches BOTH the Fast
                        # Lane (build_prompt_request via this same dict) and the
                        # Agent Lane (agent_router.route → run_agentic_turn →
                        # _build_agent_prompt renders a QUOTED MESSAGE block).
                        # Written/cleared every turn so a stale value never lingers.
                        _reply_ctx = await _reply_context_from_message(_queued_msg)
                        if _reply_ctx is not None:
                            context["reply_context"] = _reply_ctx
                        else:
                            context.pop("reply_context", None)

                        # Propagate the structural in-world player-chat marker so
                        # message_chain can treat a reactive vessel player turn as
                        # user-facing (and demand a reply) while leaving Synth's own
                        # autonomous vessel perceptions/will-beats unaffected. Set by
                        # the vessel interface from event kind + actor presence, never
                        # from message text. Written both True and False so a stale
                        # value from a previous turn never lingers on the context.
                        if getattr(_queued_msg, "_vessel_player_chat", False):
                            context["vessel_player_chat"] = True
                        else:
                            context.pop("vessel_player_chat", None)

                        # Propagate trainer flag so plugin_instance can route
                        # to TRAINER_CORTEX when a scope override is configured.
                        if is_trainer:
                            context["is_trainer"] = True

                        # Propagate per-message history_scope when present so prompt_engine/history_engine can honour it
                        hs = final.get("history_scope")
                        if hs is not None:
                            context["history_scope"] = hs
                            log_debug(
                                f"[QUEUE] Propagated history_scope into context: {hs}"
                            )

                        log_debug(
                            f"[QUEUE] Added interface_path to context: {interface_path}"
                        )
                        try:
                            # Extra debug: log processing context to aid diagnosing timeouts/routing
                            keys = list(context.keys())
                        except Exception:
                            keys = []
                        log_debug(
                            f"[QUEUE] PROCESSING CONTEXT: interface={interface_id}, interface_path={interface_path}, chat_id={chat_id}, thread_id={thread_id}, context_keys={keys}, message_preview={(getattr(final.get('message'), 'text', None) or '')[:200]}"
                        )
                    else:
                        log_warning(
                            "[QUEUE] Context is not a dict, cannot add interface_path"
                        )

                    async def _call_bot_generation_start() -> None:
                        # "typing…" in the chat while the model generates (interfaces
                        # that can show it implement send_activity; core/chat_activity).
                        await chat_activity.begin(interface_path)
                        try:
                            bot_obj = final.get("bot")
                            if bot_obj is None:
                                return
                            fn = getattr(bot_obj, "on_generation_start", None)
                            if fn is None:
                                return
                            if inspect.iscoroutinefunction(fn):
                                await fn(
                                    interface_path=interface_path,
                                    context=context,
                                    message=final.get("message"),
                                )
                            else:
                                fn(
                                    interface_path=interface_path,
                                    context=context,
                                    message=final.get("message"),
                                )
                        except Exception as hook_exc:
                            log_debug(
                                f"[QUEUE] on_generation_start hook failed for {interface_path}: {hook_exc}"
                            )

                    # NOTE: closures below that can run *deferred* (via
                    # add_done_callback after the loop has moved on) bind the
                    # current item's values as keyword defaults — loop variables
                    # share one cell across iterations, so reading them late
                    # would target the wrong queue item (same trick as
                    # _bg_done_cb further down).
                    def _resolve_generation_animation_state(
                        event: str,
                        *,
                        _final: dict = final,
                        _interface_path: str = interface_path,
                    ) -> str:
                        """Resolve an animation state name for generation lifecycle.

                        Priority (best-effort):
                        1) context overrides (interface can set these when enqueueing)
                        2) optional interface methods (duck-typed)
                        3) defaults: start->write, end->idle

                        Supported context keys:
                        - generation_animation_state_start / generation_animation_state_end
                        - animation_state_on_generation_start / animation_state_on_generation_end
                        """
                        default_state = "write" if event == "start" else "idle"

                        context_obj = _final.get("context")
                        if isinstance(context_obj, dict):
                            if event == "start" and is_voice_reply(context_obj):
                                # Spoken reply: no writing phase, the avatar stays in THINK
                                # until the audio starts (Karada fires TALK).
                                return "think"
                            if event == "start":
                                for k in (
                                    "generation_animation_state_start",
                                    "animation_state_on_generation_start",
                                ):
                                    v = context_obj.get(k)
                                    if isinstance(v, str) and v.strip():
                                        return v.strip()
                            else:
                                for k in (
                                    "generation_animation_state_end",
                                    "animation_state_on_generation_end",
                                ):
                                    v = context_obj.get(k)
                                    if isinstance(v, str) and v.strip():
                                        return v.strip()

                        try:
                            iface_id = _final.get("interface")
                            iface = (
                                INTERFACE_REGISTRY.get(iface_id) if iface_id else None
                            )
                        except Exception:
                            iface = None

                        # Optional interface methods (duck-typed)
                        try:
                            if iface is not None:
                                fn = getattr(
                                    iface,
                                    "get_animation_state_for_generation_event",
                                    None,
                                )
                                if callable(fn):
                                    v = fn(
                                        event=event,
                                        interface_path=_interface_path,
                                        context=context_obj,
                                        message=_final.get("message"),
                                    )
                                    if isinstance(v, str) and v.strip():
                                        return v.strip()
                        except Exception:
                            pass

                        try:
                            if iface is not None:
                                fn = getattr(
                                    iface, "get_generation_animation_states", None
                                )
                                if callable(fn):
                                    res = fn(
                                        interface_path=_interface_path,
                                        context=context_obj,
                                        message=_final.get("message"),
                                    )
                                    # Accept (start, end) or dict-like
                                    if isinstance(res, (tuple, list)) and len(res) >= 2:
                                        v = res[0] if event == "start" else res[1]
                                        if isinstance(v, str) and v.strip():
                                            return v.strip()
                                    if isinstance(res, dict):
                                        v = res.get(event)
                                        if isinstance(v, str) and v.strip():
                                            return v.strip()
                        except Exception:
                            pass

                        return default_state

                    async def _broadcast_global_animation_state(
                        state: str, *, _final: dict = final
                    ) -> None:
                        """Best-effort global animation state update (broadcast to all WebUI clients).

                        Some interfaces (e.g. a user-account client) pass a raw Bot object which does not
                        implement generation hooks; this keeps the THINK → WRITE → IDLE flow
                        consistent with `plan-animationHandlerVrm.prompt.md`.
                        """
                        # Allow interfaces to disable core broadcast if they manage it themselves.
                        context_obj = _final.get("context")
                        if (
                            isinstance(context_obj, dict)
                            and context_obj.get("core_animation_broadcast") is False
                        ):
                            return

                        try:
                            from core.persona_manager import get_persona_manager

                            pm = get_persona_manager()
                            if pm:
                                await pm.set_animation_state(state, session_id=None)
                        except Exception as anim_exc:
                            log_debug(
                                f"[QUEUE] Failed to broadcast animation state '{state}': {anim_exc}"
                            )

                    async def _call_bot_generation_end(
                        task: asyncio.Task,
                        *,
                        _final: dict = final,
                        _interface_path: str = interface_path,
                        _context: Any = context,
                    ) -> None:
                        await chat_activity.end(_interface_path)
                        try:
                            bot_obj = _final.get("bot")
                            if bot_obj is None:
                                return
                            fn = getattr(bot_obj, "on_generation_end", None)
                            if fn is None:
                                return
                            success = True
                            try:
                                exc = task.exception()
                                success = exc is None
                            except (Exception, asyncio.CancelledError):
                                success = False
                            if inspect.iscoroutinefunction(fn):
                                await fn(
                                    interface_path=_interface_path,
                                    success=success,
                                    context=_context,
                                    message=_final.get("message"),
                                )
                            else:
                                fn(
                                    interface_path=_interface_path,
                                    success=success,
                                    context=_context,
                                    message=_final.get("message"),
                                )
                        except Exception as hook_exc:
                            log_debug(
                                f"[QUEUE] on_generation_end hook failed for {_interface_path}: {hook_exc}"
                            )

                    try:
                        # A Grillo beat must never pre-empt another Grillo beat:
                        # they share the ``grillo/-1`` path, and cancelling the
                        # in-flight one silently discards its model call (the
                        # diary consolidator was cancelled by the observer beat
                        # on every run, so its day was never merged). Only a real
                        # user message pre-empts a running background beat.
                        _incoming_is_beat = _is_beat_message(context)

                        # Cancel any running LOW_PRIORITY background task for the
                        # same interface_path IMMEDIATELY — before any event-loop
                        # yields — so the Grillo task cannot make further progress
                        # (e.g. write to chat history) between now and when we
                        # actually start processing the user message.
                        _existing_bg = _bg_tasks.get(interface_path)
                        if _existing_bg is not None and _existing_bg.task.done():
                            _bg_tasks.pop(interface_path, None)
                            _existing_bg = None
                        if (
                            _should_cancel_background_task(
                                _existing_bg, context=context
                            )
                            and _existing_bg is not None
                        ):
                            _bg_tasks.pop(interface_path, None)
                            _existing_bg.task.cancel()
                            log_info(
                                f"[QUEUE] Cancelled LOW_PRIORITY background task for {interface_path} "
                                f"(superseded by incoming user message)"
                            )

                        # Also cancel any Grillo-internal background beats (keyed as
                        # "grillo/…"). These run under a different interface_path but
                        # share the event loop and can interleave between Iris/Auris
                        # analysis and LLM prompt construction inside
                        # handle_incoming_message. Direct user requests always
                        # take priority over background Grillo beats.
                        for _gk in [
                            k
                            for k in list(_bg_tasks)
                            if k.startswith("grillo/") and not _incoming_is_beat
                        ]:
                            _gt = _bg_tasks.get(_gk)
                            if _gt is not None and _gt.task.done():
                                _bg_tasks.pop(_gk, None)
                                _gt = None
                            if _gt is not None and not _gt.task.done():
                                _bg_tasks.pop(_gk, None)
                                _gt.task.cancel()
                                log_info(
                                    f"[QUEUE] Cancelled Grillo internal beat {_gk} "
                                    f"(user message arrived for {interface_path})"
                                )

                        # Ensure the message object has normalized user fields and date
                        try:
                            ensure_message_user_fields(final.get("message"))
                        except Exception:
                            log_debug(
                                "[QUEUE] Failed to normalise message fields in consumer loop"
                            )

                        # Optional: notify the interface/bot that generation is starting.
                        # This is intentionally duck-typed so the core does not hard-code interface logic.
                        await _call_bot_generation_start()

                        # Global animation flow: when generation starts, switch to an interface-defined
                        # state (default: 'write'). This keeps THINK → (WRITE|TALK|...) consistent.
                        await _broadcast_global_animation_state(
                            _resolve_generation_animation_state("start")
                        )

                        # Zen-based LLMs manage browser state and cannot be safely
                        # cancelled mid-flight. All other engines (HTTP-based Gemini, OpenAI, …)
                        # support asyncio cancellation and should be stopped on timeout so they
                        # don't deliver a "ghost" reply after the fallback has already been sent.
                        task_is_cancellable = getattr(
                            plugin_instance, "task_cancellable", True
                        )

                        # Run message processing in a Task so we can apply a per-element timeout.
                        processing_task = asyncio.create_task(
                            plugin_instance.handle_incoming_message(
                                final["bot"],
                                final["message"],
                                context,
                                final.get("interface"),
                            )
                        )
                        response_future = final.get("response_future")
                        _register_call_turn(
                            final, processing_task, priority, task_is_cancellable
                        )
                        log_debug(
                            f"[QUEUE] Dispatched handle_incoming_message task for interface_path={interface_path}, interface={final.get('interface')} cancellable={task_is_cancellable}"
                        )

                        # If this is a background item, do not await it - run in background
                        # so long-running background beats (e.g., G.R.I.L.L.O.) do not block
                        # processing of regular user messages. Threshold check on the
                        # semantic priority (any band at/below PRIORITY_LOW is background).
                        if priority <= PRIORITY_BACKGROUND_THRESHOLD:
                            log_debug(
                                f"[QUEUE] Low-priority task scheduled as background for interface_path={interface_path}; not awaiting"
                            )

                            if (
                                response_future is not None
                                and not response_future.done()
                            ):
                                response_future.set_exception(
                                    RuntimeError(
                                        "enqueue_and_wait cannot wait for low-priority background tasks"
                                    )
                                )

                            # Track this background task so it can be cancelled if a
                            # user message arrives for the same interface_path.
                            _bg_entry = _BackgroundTaskEntry(
                                task=processing_task,
                                cancel_on_user_message=_should_cancel_low_priority_on_user_message(
                                    context
                                ),
                            )
                            _bg_tasks[interface_path] = _bg_entry

                            # Ensure generation_end hook is called when background task completes.
                            # Bind the current iteration's closure: the callback fires after the
                            # loop has moved on and the name would resolve to a newer item's hook.
                            processing_task.add_done_callback(
                                lambda t, _cb=_call_bot_generation_end: (
                                    asyncio.create_task(_cb(t))
                                )
                            )

                            # Clean up tracking and log exceptions when done
                            _captured_ipath = interface_path  # capture for closure

                            def _bg_done_cb(
                                t: asyncio.Task,
                                _ipath: str = _captured_ipath,
                                _entry: _BackgroundTaskEntry = _bg_entry,
                            ) -> None:
                                # Remove from tracking dict
                                current_entry = _bg_tasks.get(_ipath)
                                if current_entry is _entry:
                                    _bg_tasks.pop(_ipath, None)
                                try:
                                    exc = t.exception()
                                    if exc is not None:
                                        log_warning(
                                            f"[QUEUE] Background task for {_ipath} raised: {exc}"
                                        )
                                except asyncio.CancelledError:
                                    log_info(
                                        f"[QUEUE] Background task for {_ipath} was cancelled (user message arrived)"
                                    )
                                except Exception:
                                    pass

                            processing_task.add_done_callback(_bg_done_cb)

                            # The consumer moves on at once; the card ends with the task.
                            _bg_card = turn_cards.detach()
                            processing_task.add_done_callback(
                                lambda t, _card=_bg_card: turn_cards.finish_card(
                                    _card,
                                    failed=t.cancelled() or t.exception() is not None,
                                )
                            )

                            # Continue to next queued item without waiting
                            continue

                        timed_out = False
                        interrupted = False
                        try:
                            await asyncio.wait_for(
                                processing_task, timeout=timeout_seconds
                            )
                        except asyncio.CancelledError:
                            # Only a deliberate interruption of a young call turn is
                            # absorbed here; any other cancellation still propagates.
                            if not _call_turn_interrupted(processing_task):
                                raise
                            interrupted = True
                            await _requeue_interrupted(final, priority)
                        except asyncio.TimeoutError:
                            timed_out = True
                            log_error(
                                f"[QUEUE] Message processing timed out after {timeout_seconds}s for chat {chat_id}"  # log uses whatever timeout is active
                            )
                            # Additional debug to capture routing context when timeouts occur
                            try:
                                log_debug(
                                    f"[QUEUE] TIMEOUT CONTEXT: interface={final.get('interface')}, interface_path={interface_path}, chat_id={chat_id}, thread_id={thread_id}, message_preview={(getattr(final.get('message'), 'text', None) or '')[:200]}"
                                )
                            except Exception:
                                pass

                            # Attempt to send a fallback message so the client isn't left waiting.
                            try:
                                from core.message_chain import send_llm_fallback_message

                                await send_llm_fallback_message(
                                    final.get("bot"),
                                    final.get("message"),
                                    failure_reason=f"timeout after {timeout_seconds}s",
                                    context=context,
                                )
                                log_debug(
                                    f"[QUEUE] Sent fallback message due to timeout to {interface_path}"
                                )
                            except Exception as send_exc:
                                log_warning(
                                    f"[QUEUE] Failed to send fallback message on timeout for chat {chat_id}: {send_exc}"
                                )

                            if task_is_cancellable:
                                # Cancel the task immediately so no delayed "ghost" response
                                # arrives after the fallback has already been sent to the user.
                                processing_task.cancel()
                                try:
                                    await asyncio.wait_for(
                                        asyncio.shield(processing_task), timeout=2
                                    )
                                except (
                                    asyncio.TimeoutError,
                                    asyncio.CancelledError,
                                    Exception,
                                ):
                                    pass
                                try:
                                    await _call_bot_generation_end(processing_task)
                                except Exception:
                                    pass
                                log_debug(
                                    f"[QUEUE] Processing task cancelled after timeout for chat {chat_id}"
                                )
                            else:
                                # Non-cancellable engine (e.g. Zen) — let task finish in
                                # background and clean up when it eventually completes.
                                log_debug(
                                    f"[QUEUE] Processing task kept alive (non-cancellable engine) for chat {chat_id}"
                                )

                                async def _clear_processing_when_done(
                                    *,
                                    _ptask: asyncio.Task = processing_task,
                                    _chat_id: Any = chat_id,
                                    _ipath: str = interface_path,
                                    _end_cb: Any = _call_bot_generation_end,
                                    _broadcast: Any = _broadcast_global_animation_state,
                                    _resolve: Any = _resolve_generation_animation_state,
                                ) -> None:
                                    # Runs via add_done_callback after the loop has moved
                                    # on — all loop variables and per-iteration closures
                                    # must be bound as defaults, not read from the cells.
                                    try:
                                        try:
                                            exc = _ptask.exception()
                                            if exc is not None:
                                                log_warning(
                                                    f"[QUEUE] Background processing task error for chat {_chat_id}: {exc}"
                                                )
                                        except asyncio.CancelledError:
                                            return
                                        except Exception:
                                            pass

                                        try:
                                            await _end_cb(_ptask)
                                        except Exception:
                                            pass

                                        still_pending = False
                                        for prio, _, queued_item in list(
                                            _get_queue()._queue
                                        ):
                                            item_chat = (
                                                queued_item.get("chat_id")
                                                if isinstance(queued_item, dict)
                                                else getattr(
                                                    queued_item, "chat_id", None
                                                )
                                            )
                                            if item_chat == _chat_id:
                                                still_pending = True
                                                break
                                        if not still_pending:
                                            try:
                                                existing_meta = (
                                                    await get_session_meta_fn(_ipath)
                                                    or {}
                                                )
                                                existing_meta["processing"] = False
                                                await set_session_meta_fn(
                                                    _ipath, existing_meta
                                                )
                                            except Exception as set_e:
                                                log_debug(
                                                    f"[QUEUE] Failed to clear processing session meta (background): {set_e}"
                                                )
                                            await _broadcast(_resolve("end"))
                                    except Exception as e:
                                        log_debug(
                                            f"[QUEUE] Error in background completion handler for chat {_chat_id}: {e}"
                                        )

                                try:
                                    processing_task.add_done_callback(
                                        lambda _t, _cb=_clear_processing_when_done: (
                                            asyncio.create_task(_cb())
                                        )
                                    )
                                except Exception as cb_e:
                                    log_debug(
                                        f"[QUEUE] Failed to attach background completion callback: {cb_e}"
                                    )
                        finally:
                            if (
                                response_future is not None
                                and not response_future.done()
                            ):
                                if interrupted:
                                    # The re-queued turn resolves it when it is answered.
                                    pass
                                elif processing_task.done():
                                    try:
                                        response_future.set_result(
                                            processing_task.result()
                                        )
                                    except Exception as exc:
                                        _note_turn_failed(
                                            f"{type(exc).__name__}: {exc}"
                                        )
                                        response_future.set_exception(exc)
                                elif timed_out:
                                    _note_turn_failed(
                                        "the turn took too long and was stopped"
                                    )
                                    response_future.set_exception(
                                        asyncio.TimeoutError(
                                            f"Message processing timed out after {timeout_seconds}s"
                                        )
                                    )

                            # If we completed within the timeout (success or error), notify generation end now.
                            if not timed_out:
                                try:
                                    await _call_bot_generation_end(processing_task)
                                except Exception:
                                    pass
                    except asyncio.TimeoutError:
                        # (handled above)
                        pass
                    finally:
                        # Unmark processing for this session if no more messages are pending
                        try:
                            # If we timed out and left processing running in background,
                            # keep the session marked as processing until the callback clears it.
                            if "timed_out" in locals() and timed_out:
                                still_pending = True
                            else:
                                # Check for any remaining queued messages for the same chat
                                still_pending = False
                                for prio, _, queued_item in list(_get_queue()._queue):
                                    item_chat = (
                                        queued_item.get("chat_id")
                                        if isinstance(queued_item, dict)
                                        else queued_item.chat_id
                                    )
                                    if item_chat == chat_id:
                                        still_pending = True
                                        break
                            if not still_pending:
                                try:
                                    existing_meta = (
                                        await get_session_meta_fn(interface_path) or {}
                                    )
                                    existing_meta["processing"] = False
                                    await set_session_meta_fn(
                                        interface_path, existing_meta
                                    )
                                except Exception as set_e:
                                    log_debug(
                                        f"[QUEUE] Failed to clear processing session meta: {set_e}"
                                    )

                                # Return to IDLE when this chat is done processing.
                                await _broadcast_global_animation_state(
                                    _resolve_generation_animation_state("end")
                                )
                        except Exception as pending_e:
                            log_debug(
                                f"[QUEUE] Error checking pending queue for chat {chat_id}: {pending_e}"
                            )
            except Exception as e:  # pragma: no cover - plugin may misbehave
                _note_turn_failed(f"{type(e).__name__}: {e}")
                log_error(
                    f"[ERROR] Failed to process message from chat {final['chat_id']}: {e}\n{traceback.format_exc()}",
                )
                bot = final.get("bot")
                chat_id = final.get("chat_id")
                thread_id = final.get("thread_id")
                try:
                    if bot and chat_id:
                        kwargs = {"chat_id": chat_id, "text": "😵‍💫"}
                        if thread_id:
                            # Convert thread_id to int if it's a string
                            if isinstance(thread_id, str) and thread_id.isdigit():
                                thread_id = int(thread_id)
                            kwargs["message_thread_id"] = thread_id
                        reply_msg = final.get("message")
                        reply_id = getattr(reply_msg, "message_id", None)
                        if reply_id:
                            kwargs["reply_to_message_id"] = reply_id
                        await bot.send_message(**kwargs)
                except Exception as send_err:  # pragma: no cover - best effort
                    log_warning(f"[QUEUE] Failed to send fallback message: {send_err}")
            finally:
                _clear_item_in_flight()
                _clear_call_turn()
                for _ in batch:
                    _get_queue().task_done()
        except asyncio.CancelledError:
            if _shutdown_requested:
                log_info("[QUEUE] Consumer loop cancelled (deliberate shutdown)")
                break
            # An *accidental* cancellation (e.g. a per-message timeout cancel that
            # propagated up, or a structured-concurrency parent cancel) must NOT
            # silently kill the consumer forever. Re-raise so the supervisor
            # watchdog detects the dead task and restarts it.
            log_warning(
                "[QUEUE] Consumer loop received an unexpected cancellation; "
                "re-raising so the supervisor can restart it"
            )
            raise
        except Exception as e:
            log_error(
                f"[QUEUE] Unexpected error in consumer loop: {repr(e)}\n{traceback.format_exc()}"
            )
            # A stale-loop error means every subsequent iteration will fail the
            # same way.  Break immediately rather than spinning and spamming logs.
            if isinstance(e, RuntimeError) and "bound to a different event loop" in str(
                e
            ):
                log_error(
                    "[QUEUE] Consumer stopping: queue bound to wrong event loop. Call run() to reinitialize."
                )
                break


async def enqueue_event(bot, prompt_data, event_id: int = None) -> None:
    """Enqueue an event prompt with highest priority."""
    # Debug log to verify the payload content
    log_debug(f"[QUEUE] Verifying event payload: {prompt_data}")

    # Check required fields in the payload - adjust for the actual structure
    payload = prompt_data.get("input", {}).get("payload", {})
    if not payload.get("description"):
        log_error(
            "[QUEUE] Invalid event payload: missing 'description' in input.payload"
        )
        return

    item = {
        "bot": bot,
        "message": None,  # Events don't have actual messages
        "chat_id": "TARDIS/system/events",
        "thread_id": None,
        "interface": bot.__class__.__name__ if bot else None,
        "timestamp": time.time(),
        "context": {"event_id": event_id} if event_id else {},
        "priority": True,
        "event_prompt": prompt_data,  # Special event data
    }

    # Check to avoid duplicates in the queue
    for prio, cnt, queued_item in list(_get_queue()._queue):
        if queued_item.get("event_prompt") == prompt_data:
            log_warning("[QUEUE] Duplicate event detected, not added to the queue")
            return

    global _counter
    _counter += 1
    await _get_queue().put((_heap_key(PRIORITY_URGENT), _counter, item))
    log_debug(f"[QUEUE] Event added to the queue with priority: {prompt_data}")
    log_debug(f"[QUEUE] Current queue state: {list(_get_queue()._queue)}")


def _start_consumer_task() -> None:
    """(Re)create the consumer task if it is missing or finished."""
    global _consumer_task

    if _consumer_task and not _consumer_task.done():
        return

    _consumer_task = asyncio.create_task(_consumer_loop())
    log_info("[QUEUE] Consumer task started")


async def _supervisor_loop() -> None:
    """Watchdog that keeps the consumer alive.

    A single hung LLM generation (e.g. a Zen engine that stalls) can trigger
    a per-message timeout whose cancellation propagates up and kills the consumer
    task. Without supervision the consumer never restarts, so every subsequent
    message queues silently and is never processed. This loop detects a dead
    consumer and restarts it, unless a deliberate shutdown was requested.
    """
    log_info("[QUEUE] Consumer supervisor started")
    while not _shutdown_requested:
        try:
            await asyncio.sleep(_SUPERVISOR_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            break

        if _shutdown_requested:
            break

        task = _consumer_task
        if task is None or task.done():
            # Surface why the previous consumer died, for diagnostics.
            if task is not None:
                try:
                    exc = task.exception()
                    if exc is not None:
                        log_warning(
                            f"[QUEUE] Supervisor: consumer task died with {exc!r}; restarting"
                        )
                    else:
                        log_warning(
                            "[QUEUE] Supervisor: consumer task exited unexpectedly; restarting"
                        )
                except asyncio.CancelledError:
                    log_warning(
                        "[QUEUE] Supervisor: consumer task was cancelled; restarting"
                    )
                except asyncio.InvalidStateError:
                    # Should not happen (task.done() is True), guard anyway.
                    pass
            _start_consumer_task()

        stalled = _stalled_item_report()
        if stalled is not None:
            stalled_label, stalled_seconds = stalled
            log_warning(
                f"[QUEUE] Consumer has been processing {stalled_label} for "
                f"{stalled_seconds:.0f}s without completing it — an LLM "
                "generation is stalled, and every queued chat, event and beat "
                "waits behind it until the request returns or "
                "LLM_GENERATION_TIMEOUT_SEC expires"
            )

    log_info("[QUEUE] Consumer supervisor stopped")


async def run() -> None:
    """Convenience wrapper to launch the consumer task if not running."""
    global _supervisor_task, _shutdown_requested

    # A fresh run() clears any previous shutdown request.
    _shutdown_requested = False

    if _consumer_task and not _consumer_task.done():
        log_debug("[QUEUE] Consumer already running")
    else:
        # Ensure the queue primitives are initialized on the active event loop.
        _get_queue()
        _get_lock()
        _start_consumer_task()

    # Launch the supervisor watchdog once.
    if _supervisor_task is None or _supervisor_task.done():
        _supervisor_task = asyncio.create_task(_supervisor_loop())


async def stop() -> None:
    """Deliberately stop the consumer and supervisor (e.g. on shutdown)."""
    global _shutdown_requested, _consumer_task, _supervisor_task

    _shutdown_requested = True

    for task in (_supervisor_task, _consumer_task):
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                pass

    _consumer_task = None
    _supervisor_task = None
    log_info("[QUEUE] Consumer and supervisor stopped")
