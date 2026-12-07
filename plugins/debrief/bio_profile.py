"""What the Debrief step needs to keep a person's Bio Manager profile.

Not a plugin (no ``PLUGIN_CLASS``): the one Debrief plugin,
:mod:`debrief_situational_notes`, asks the model for the situational notes *and*
for what the exchange taught about the person, and hands the second half to
:func:`file_bio`. The profile store and its privacy rules stay in
``plugins/bio_manager``.

Scope, deliberately narrow:

* only the person who wrote the turn, and only what **they** said about
  themselves (the persona's reply is shown for context, never as evidence);
* never a bot, never an interface's pseudo-user (``-1``, ``0``);
* ``feelings`` are the persona's own, towards that person, judged from how the
  exchange went.
"""

from __future__ import annotations

from typing import Any, Dict, List

from core.logging_utils import log_debug, log_info, log_warning

# Ids an interface uses for "nobody in particular": no real person to profile.
_PSEUDO_USER_IDS = frozenset({"", "-1", "0", "0.0", "none"})

_MAX_ITEM_CHARS = 120
_MAX_LIST_ITEMS = 3
_MAX_FEELINGS = 5

BIO_INSTRUCTIONS = (
    "ALSO keep the PROFILE of the human who spoke (the 'Current profile' shown to "
    "you), in the 'bio' object. This is the opposite of the notes above: LASTING "
    "facts the human stated about THEMSELVES, still true next month: who they are "
    "(job, home town, family, languages, skills, background), what they like, what "
    "they dislike, what they ask to be called, dated events of their life worth "
    "remembering.\n"
    "- Rest every fact on the HUMAN's own words. What the persona said never counts "
    "as evidence, and neither does something the human merely asked about. A joke, "
    "a hypothesis, a role-play line or a denial is not a fact.\n"
    "- Nothing about other people, unless it is a lasting fact about the human's "
    "own life ('my sister lives in Osaka' is about the human's family).\n"
    "- Do not repeat what the profile already says, in any wording or language: "
    "report only what is NEW. If the human CORRECTS something in it, report the "
    "corrected fact under 'facts'.\n"
    "- A fact is a short self-contained sentence in the language the human uses, in "
    "the third person ('Works as a nurse'), with no relative time words ('today', "
    "'last week'): give the absolute date if one matters.\n"
    "- likes / not_likes: short noun phrases. known_as: only names or nicknames the "
    "human says they go by or asks to be called. past_events: dated milestones as "
    '{"date": "YYYY-MM-DD or YYYY-MM or YYYY", "summary": ...}.\n'
    "- feelings: how the PERSONA feels towards this human after this exchange, as "
    '[{"type": a single lowercase word such as fond, annoyed, worried, amused, '
    '"intensity": 1-10}]. Report a feeling only when the exchange gave a reason to '
    "feel it or to change one; a type already in the profile with a new intensity "
    "replaces the old one.\n"
    "- Never include secrets, passwords, exact addresses, phone numbers, or health, "
    "money or legal details.\n"
    'The "bio" object is {"facts": [], "likes": [], "not_likes": [], "known_as": '
    '[], "past_events": [], "feelings": []}; empty lists when nothing lasting was '
    'said. It goes next to "notes" in the JSON you return.'
)


def _clean_text(value: Any, limit: int = _MAX_ITEM_CHARS) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit].rstrip()


def _fold(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def new_items(values: Any, existing: List[Any], limit: int) -> List[str]:
    """New short strings from ``values``: trimmed, deduplicated, not already stored."""
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    known = {_fold(item) for item in existing if isinstance(item, str)}
    chosen: List[str] = []
    for raw in values:
        text = _clean_text(raw)
        key = _fold(text)
        if not text or key in known:
            continue
        known.add(key)
        chosen.append(text)
        if len(chosen) >= limit:
            break
    return chosen


def new_events(values: Any, existing: List[Any], limit: int) -> List[Dict[str, str]]:
    """New ``{"date", "summary"}`` events, not already stored (by summary)."""
    if not isinstance(values, list):
        return []
    known = {
        _fold(event.get("summary"))
        for event in existing
        if isinstance(event, dict) and event.get("summary")
    }
    chosen: List[Dict[str, str]] = []
    for raw in values:
        if not isinstance(raw, dict):
            continue
        summary = _clean_text(raw.get("summary"))
        key = _fold(summary)
        if not summary or key in known:
            continue
        known.add(key)
        chosen.append({"date": _clean_text(raw.get("date"), 32), "summary": summary})
        if len(chosen) >= limit:
            break
    return chosen


def merge_feelings(existing: List[Any], reported: Any) -> List[Dict[str, Any]] | None:
    """The persona's feelings after ``reported``, or ``None`` when nothing changes.

    A type already stored takes the new intensity; a new type is added and the list
    keeps the most recent few, so it cannot grow without bound.
    """
    if not isinstance(reported, list):
        return None
    feelings = [dict(f) for f in existing if isinstance(f, dict) and f.get("type")]
    changed = False
    for raw in reported:
        if not isinstance(raw, dict):
            continue
        kind = _fold(raw.get("type"))
        try:
            intensity = max(1, min(10, int(raw.get("intensity"))))
        except (TypeError, ValueError):
            continue
        if not kind or " " in kind:
            continue
        for feeling in feelings:
            if _fold(feeling.get("type")) == kind:
                if feeling.get("intensity") != intensity:
                    feeling["intensity"] = intensity
                    changed = True
                break
        else:
            feelings.append({"type": kind, "intensity": intensity})
            changed = True
    if not changed:
        return None
    return feelings[-_MAX_FEELINGS:]


def merge_information(existing: str, facts: List[str], max_chars: int) -> str:
    """The profile text with ``facts`` appended, the oldest dropped past ``max_chars``.

    Facts are whole sentences kept on their own lines, so dropping never cuts one in
    half. The first line is kept whatever happens: it is the base text of the
    profile (written by the operator or by the persona), and only the facts filed
    after it are rotated out. A fact that cannot fit beside the base is not filed.
    """
    lines = [line.strip() for line in str(existing or "").splitlines() if line.strip()]
    for fact in facts:
        if len(fact) <= max_chars:
            lines.append(fact)
    while len(lines) > 1 and len("\n".join(lines)) > max_chars:
        lines.pop(1)
    return "\n".join(lines)


def person_of_turn(original_message: Any, context: Dict[str, Any]) -> str | None:
    """Id of the person to profile, or ``None`` when there is nobody to."""
    sender = getattr(original_message, "from_user", None)
    person_id = str(getattr(sender, "id", "") or "").strip()
    if person_id.lower() in _PSEUDO_USER_IDS:
        return None
    try:
        from core.bot_ward import is_bot_sender

        if is_bot_sender(
            original_message,
            getattr(original_message, "interface_path", None)
            or context.get("interface_path"),
        ):
            return None
    except Exception as exc:
        log_debug(f"[debrief_bio] bot check failed: {exc}")
    return person_id


async def load_profile(person_id: str) -> Dict[str, Any]:
    """The stored profile of ``person_id`` (empty when none, or no Bio Manager)."""
    try:
        from plugins.bio_manager.bio_manager import _get_bio_full_async
    except Exception as exc:
        log_debug(f"[debrief_bio] bio_manager unavailable: {exc}")
        return {}
    try:
        return await _get_bio_full_async(person_id)
    except Exception as exc:
        log_warning(f"[debrief_bio] could not read profile of {person_id}: {exc}")
        return {}


def profile_block(profile: Dict[str, Any]) -> str:
    """The stored profile as plain labelled text for the extraction prompt."""

    def joined(key: str) -> str:
        return ", ".join(str(item) for item in profile.get(key) or []) or "(none)"

    events = [
        f"{e.get('date', '')} {e.get('summary', '')}".strip()
        for e in (profile.get("past_events") or [])[-8:]
        if isinstance(e, dict)
    ]
    feelings = [
        f"{f.get('type')} {f.get('intensity')}"
        for f in profile.get("feelings") or []
        if isinstance(f, dict)
    ]
    return "Current profile:\n" + "\n".join(
        [
            f"information: {profile.get('information') or '(empty)'}",
            f"known_as: {joined('known_as')}",
            f"likes: {joined('likes')}",
            f"not_likes: {joined('not_likes')}",
            f"past_events: {'; '.join(events) or '(none)'}",
            f"persona feelings towards them: {', '.join(feelings) or '(none)'}",
        ]
    )


async def file_bio(
    person_id: str,
    bio: Any,
    profile: Dict[str, Any],
    *,
    max_facts: int,
    information_max: int,
) -> List[str]:
    """File what ``bio`` (the model's ``"bio"`` object) taught about the person.

    Returns the names of the fields written. Nothing here raises: a failed write is
    logged and the Debrief carries on.
    """
    if not isinstance(bio, dict):
        return []
    facts = new_items(bio.get("facts"), [], max_facts)
    # A fact is only worth a line if the profile does not already say it.
    stored_text = _fold(profile.get("information"))
    facts = [fact for fact in facts if _fold(fact) not in stored_text]

    updates: Dict[str, Any] = {}
    if facts:
        updates["information"] = merge_information(
            str(profile.get("information") or ""), facts, information_max
        )
    for field in ("likes", "not_likes", "known_as"):
        stored = [i for i in profile.get(field) or [] if isinstance(i, str)]
        limit = _MAX_LIST_ITEMS if field == "known_as" else max_facts
        added = new_items(bio.get(field), stored, limit)
        if added:
            updates[field] = stored + added
    stored_events = [e for e in profile.get("past_events") or [] if isinstance(e, dict)]
    events = new_events(bio.get("past_events"), stored_events, 2)
    if events:
        updates["past_events"] = stored_events + events
    feelings = merge_feelings(profile.get("feelings") or [], bio.get("feelings"))
    if feelings is not None:
        updates["feelings"] = feelings
    if not updates:
        return []

    try:
        from plugins.bio_manager.bio_manager import replace_bio_fields

        await replace_bio_fields(person_id, updates)
    except Exception as exc:
        log_warning(f"[debrief_bio] could not update profile of {person_id}: {exc}")
        return []
    log_info(f"[debrief_bio] profile of {person_id} updated: {sorted(updates)}")
    return sorted(updates)
