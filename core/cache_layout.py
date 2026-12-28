"""Order trusted, pre-built blocks only. Never retain or parse rendered chat content."""

from collections import deque
from hashlib import blake2b
import logging
import os
from threading import Lock

logger = logging.getLogger(__name__)
_key = os.urandom(16)
_lock = Lock()
_Pair = tuple[tuple[bytes, ...], tuple[bytes, ...]]
_recent: dict[str, deque[_Pair]] = {}


def _blocks(text: str) -> tuple[bytes, ...]:
    # Full 256-character blocks only. Bound the work on unusually long inputs.
    return tuple(
        blake2b(
            text[i - 256 : i].encode("utf-8", "surrogatepass"), key=_key, digest_size=16
        ).digest()
        for i in range(256, min(len(text), 32768) + 1, 256)
    )


def _common(a: tuple[bytes, ...], b: tuple[bytes, ...]) -> int:
    for i, (left, right) in enumerate(zip(a, b)):
        if left != right:
            return i
    return min(len(a), len(b))


def stable_enabled(route: str) -> bool:
    """Explicit settings beat installation-local opt-ins. Never cache prompt data."""
    from core.app_paths import data_root

    mode = os.getenv(
        f"SYNTH_CACHE_LAYOUT_{route.upper()}", os.getenv("SYNTH_CACHE_LAYOUT")
    )
    if mode is not None:
        return mode.strip().lower() == "stable"
    names = ["cache-layout.txt"]
    if route == "chat":
        names.insert(0, "cache-layout-chat.txt")
    for name in names:
        try:
            return (data_root() / name).read_text(encoding="ascii").strip() == "stable"
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError):
            return False
    return False


def stable_chat_enabled() -> bool:
    return stable_enabled("chat")


def live_tail(live: str, body: str, route: str) -> str:
    """Shadow compares layouts without storing content or sending another request."""
    if not body or not live:
        return live or body
    default = os.getenv("SYNTH_CACHE_LAYOUT", "shadow")
    mode = os.getenv(f"SYNTH_CACHE_LAYOUT_{route.upper()}", default).strip().lower()
    if mode == "tail":
        return body + "\n" + live
    original = live + "\n" + body
    if mode == "shadow" and logger.isEnabledFor(logging.DEBUG):
        # Interleaved jobs can evict an adjacent match without breaking reuse.
        baseline, candidate = _blocks(original), _blocks(body + "\n" + live)
        with _lock:
            window = _recent.setdefault(route, deque(maxlen=8))
            prior = tuple(window)
            window.append((baseline, candidate))
        if prior:
            scores = [(_common(a, baseline), _common(b, candidate)) for a, b in prior]
            # Compare both layouts against the SAME earlier request.
            best = max(reversed(scores), key=lambda pair: pair[1])
            logger.debug(
                "cache-layout shadow route=%s baseline_blocks=%d candidate_blocks=%d "
                "matched_baseline=%d matched_tail=%d best_baseline=%d window=%d",
                route,
                *scores[-1],
                *best,
                max(a for a, _ in scores),
                len(scores),
            )
    return original


def beat_instructions(guard: str, instructions: str, actions: list[str]) -> str:
    """Keep the no-send rule first and per-beat permissions in system instructions."""
    if not actions:
        return f"{guard} {instructions}"
    allowed = f"Allowed actions for this beat: {', '.join(actions)}."
    if stable_enabled("grillo"):
        return f"{guard} {instructions} {allowed}"
    return f"{guard} {allowed} {instructions}"


def shared_grillo_enabled() -> bool:
    from core.app_paths import data_root

    if not stable_enabled("grillo"):
        return False
    if "SYNTH_SHARED_GRILLO" in os.environ:
        return os.environ["SYNTH_SHARED_GRILLO"] == "1"
    try:
        return (data_root() / "cache-layout-grillo-shared.txt").read_text(
            encoding="ascii"
        ).strip() == "1"
    except (OSError, UnicodeError):
        return False


def split_grillo_rules(
    route: str, original: str, path: str, persona: str
) -> tuple[str, str] | None:
    """Partition trusted rule IDs only. Never split persona or rendered content."""
    from core.prompt_instructions import (
        ROUTE_GRILLO_INTERNAL,
        ROUTE_OBSERVER,
        rules_for_route,
        RULES,
        resolve_naming_hint,
        _render_rule,
        _minify,
        overlay_for_route,
    )

    if route not in (ROUTE_GRILLO_INTERNAL, ROUTE_OBSERVER) or not persona.strip():
        return None
    common = set(rules_for_route(ROUTE_GRILLO_INTERNAL)) & set(
        rules_for_route(ROUTE_OBSERVER)
    )
    common.discard("RULE_REPLY_ROUTING")
    hint = resolve_naming_hint()
    pairs = [
        (name, _render_rule(RULES[name], hint, path)) for name in rules_for_route(route)
    ]
    overlay = overlay_for_route(route)
    if _minify([*(text for _, text in pairs), overlay]) != original:
        return None
    shared = _minify([text for name, text in pairs if name in common])
    specific = _minify([*(text for name, text in pairs if name not in common), overlay])
    return (
        f"GRILLO: Only outbound may send. {persona} {shared}",
        specific,
    )
