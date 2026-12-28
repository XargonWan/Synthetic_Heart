"""The temporal block must show each situational note's own validity window.

Live (2026-09-23, the 2D instance): a prompt carried

    [Temporal context]
    - [TSC EVENT] The wedding is tomorrow (2026-09-23); the day is Dee's, ...

on a morning when the human had already said the wedding happened two mornings
earlier. The note's summary is prose written on the day it was filed, so it goes
stale in a way the model cannot see; the window the note was filed FOR is what
makes the claim readable against the Reality Anchor's current date.
"""

from __future__ import annotations

from core.prompt_engine import _build_context_summary, _temporal_note_window


def _note(**overrides: object) -> dict:
    entry = {
        "note_type": "EVENT",
        "subject": "wedding day",
        "summary": "The wedding is tomorrow (2026-09-23); the day is Dee's.",
        "priority": 3,
        "confidence": 0.9,
        "valid_from": "2026-09-23T00:32:10.682082+00:00",
        "valid_until": "2026-09-24T00:00:00+00:00",
        "source": "debrief",
    }
    entry.update(overrides)
    return entry


def test_the_block_shows_the_window_next_to_the_summary() -> None:
    text = _build_context_summary(
        {"soul_temporal_context": [_note()]}, stable_layout=False
    )

    assert "[Temporal context]" in text
    line = next(line for line in text.splitlines() if line.startswith("- [TSC"))
    assert line.startswith("- [TSC EVENT] [2026-09-23 00:32 -> 2026-09-24 00:00]")
    assert "The wedding is tomorrow (2026-09-23); the day is Dee's." in line


def test_a_note_without_bounds_is_not_given_an_expiry() -> None:
    """Missing bounds must not imply a made-up expiry."""
    text = _build_context_summary(
        {
            "soul_temporal_context": [
                _note(valid_from=None, valid_until=None, summary="Moving house.")
            ]
        },
        stable_layout=True,
    )

    assert "- [Event] Moving house." in text


def test_only_an_end_bound_is_rendered_as_an_end() -> None:
    text = _build_context_summary(
        {"soul_temporal_context": [_note(valid_from=None, summary="Moving house.")]},
        stable_layout=False,
    )

    assert "- [TSC EVENT] [until 2026-09-24 00:00] Moving house." in text


def test_stable_note_validity_is_not_event_duration():
    notes = [
        _note(
            note_type="INSTANT",
            summary="Arrived at 23:30.",
            valid_until="2027-01-01T01:00Z",
        ),
        _note(note_type="INTERVAL", summary="Away for two days."),
        _note(note_type="STATE", summary="Working.", valid_until=None),
    ]
    ctx = dict(soul_temporal_context=notes, time="03:00")
    text = _build_context_summary(ctx, stable_layout=True)
    assert "[Past occurrence]" in text and "Arrived at 23:30." in text
    assert "[Time span]" in text and "Away for two days." in text
    assert "[Temporary state]" in text and "Working." in text
    assert "TSC" not in text and "intentionally hidden" in text
    assert text.index("Current Time") < text.index("retrieval")
    assert "2027" not in text and "note valid" not in text and "NEW" not in text
    assert " -> " in _build_context_summary(ctx, stable_layout=False)
    assert " -> " in _build_context_summary(
        ctx, stable_layout=True, beat_type="observer"
    )


def test_freshness_uses_writes_not_validity():
    from core.soul.note_board import render_board
    from datetime import datetime, timezone, timedelta

    now = datetime(2027, 1, 1, 0, 10, tzinfo=timezone.utc)
    old = now - timedelta(days=4)
    fresh = now - timedelta(minutes=40)
    notes = [
        _note(summary="Older", created_at=old),
        _note(summary="Edited", created_at=old, updated_at=fresh),
        _note(summary="Fresh", created_at=fresh.isoformat(), updated_at=fresh),
        _note(summary="Future", created_at=now + timedelta(minutes=1)),
    ]
    text = "\n".join(render_board(notes, now))
    assert "[NEW 40m ago] Fresh" in text and "[UPDATED 40m ago] Edited" in text
    assert text.index("Edited") < text.index("Older") and "[filed 4d ago] Older" in text
    assert text.count("[NEW ") == 1
    later = "\n".join(render_board(notes[:3], now + timedelta(minutes=20)))
    assert (
        "[NEW " not in later
        and "[UPDATED " not in later
        and "[filed 1h ago] Fresh" in later
    )


def test_related_notes_keep_differences():
    from core.soul.note_board import render_board
    from datetime import datetime, timezone

    now = datetime(2026, 12, 27, 3, tzinfo=timezone.utc)
    summaries = [
        "On 2026-12-27 Pat bought a pie and has fruit on hand for snacking, heavy on the rum.",
        "On 2026-12-27 Pat had fruit on hand for snacking but found it heavy on the rum and disliked it.",
    ]
    notes = [
        _note(summary=summaries[0], note_type="INSTANT"),
        _note(summary="Unrelated"),
        _note(summary=summaries[1], note_type="STATE"),
        _note(summary=summaries[1], note_type="STATE"),
    ]
    text = "\n".join(render_board(notes, now))
    exact = "\n".join(render_board([notes[0], dict(notes[0], note_type="STATE")], now))
    assert (
        exact.count("bought a pie") == 1
        and "[Past occurrence] [Temporary state]" in exact
    )
    assert text.count("disliked") == 1 and text.index("disliked") < text.index(
        "Unrelated"
    )
    assert "[Past occurrence]" in text and "Related: [Temporary state]" in text
    assert "Related:" not in "\n".join(
        render_board(
            [notes[0], dict(notes[2], summary=summaries[1].replace("12-27", "12-26"))],
            now,
        )
    )


def test_cross_chat_guard_moves_with_live_content():
    ctx = dict(history_recent=["outside"], time="03:00", scene="home")
    first = _build_context_summary(ctx, stable_layout=True)
    assert (
        first.index("[Setting]")
        < first.index("OTHER chats")
        < first.index("outside")
        < first.index("Current Time")
    )
    assert sorted(first.splitlines()) == sorted(
        _build_context_summary(ctx, stable_layout=False).splitlines()
    )
    assert "outside" not in _build_context_summary(
        dict(ctx, history_recent=[]), stable_layout=True
    )
    assert "outside" not in _build_context_summary(
        ctx, stable_layout=True, is_grillo_internal=True
    )


def test_the_window_helper_tolerates_junk() -> None:
    assert _temporal_note_window("nonsense") == ""
    assert _temporal_note_window({}) == ""
    assert _temporal_note_window({"valid_from": "  "}) == ""
