"""Per-request view over already authorized and ranked notes. No persistent state."""

from datetime import datetime, timezone
import re
from typing import Any


_LABELS = {
    "EVENT": "Event",
    "INSTANT": "Past occurrence",
    "STATE": "Temporary state",
    "INTERVAL": "Time span",
}


def _utc(raw: Any) -> datetime | None:
    try:
        if isinstance(raw, str) and len(raw) > 10:
            raw = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if isinstance(raw, datetime) and raw.tzinfo is not None:
            return raw.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def _touch(note, now):
    created = _utc(note.get("created_at"))
    updated = _utc(note.get("updated_at"))
    if updated and updated <= now and (not created or updated > created):
        return updated, "updated"
    if created and created <= now:
        return created, "filed"
    return None, ""


def _age(seconds):
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit} ago"
    return "just now"


def _related(left, right):
    # Group only; different claims (especially negations) must remain visible.
    dates = r"\b\d{4}-\d{2}-\d{2}\b"
    if set(re.findall(dates, left)) != set(re.findall(dates, right)):
        return False

    def phrases(text):
        words = re.findall(r"[^\W\d_]+", re.sub(dates, "", text.casefold()[:1500]))
        return {tuple(words[i : i + 4]) for i in range(len(words) - 3)}

    common = phrases(left) & phrases(right)
    return (
        len(common) >= 2
        and len({w for phrase in common for w in phrase if len(w) >= 4}) >= 3
    )


def render_board(notes: list[dict[str, Any]], now: datetime) -> list[str]:
    """Use write age, never the validity start or model-estimated expiry."""
    rows = {}
    for note in notes:
        summary = str(note.get("summary") or note.get("subject") or "").strip()
        if not summary:
            continue
        kind = str(note.get("note_type", "?"))
        touch, verb = _touch(note, now)
        seconds = (now - touch).total_seconds() if touch else float("inf")
        key = " ".join(summary.split())
        # Preserve every classification, but print identical prose only once.
        if key not in rows:
            rows[key] = ([], seconds, verb, summary)
        kinds, previous, _, _ = rows[key]
        if kind not in kinds:
            kinds.append(kind)
        if seconds < previous:
            rows[key] = (kinds, seconds, verb, summary)

    groups: dict[str, list[str]] = {}
    # Stable partition within the existing ranked, permission-filtered selection.
    for key in sorted(rows, key=lambda k: rows[k][1] < 3600, reverse=True):
        kinds, seconds, verb, summary = rows[key]
        label = ""
        if verb:
            action = (
                ("NEW" if verb == "filed" else "UPDATED") if seconds < 3600 else verb
            )
            label = f" [{action} {_age(seconds)}]"
        tags = " ".join(f"[{_LABELS.get(kind.upper(), 'Note')}]" for kind in kinds)
        group = next((other for other in groups if _related(other, key)), key)
        groups.setdefault(group, []).append(f"{tags}{label} {summary}")

    lines = []
    if groups and any(
        n.get("created_at")
        or n.get("updated_at")
        or n.get("valid_from")
        or n.get("valid_until")
        for n in notes
    ):
        lines.append(
            "Ages track note writes, not events. Recent = last hour. Expiry times are intentionally hidden: automatic retrieval limits, not event deadlines. Use the text for dates and durations."
        )
    for group_lines in groups.values():
        for i, line in enumerate(group_lines):
            lines.append(("  Related: " if i else "- ") + line)
    return lines
