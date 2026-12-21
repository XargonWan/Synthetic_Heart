"""Tests for the bio half of the Debrief plugin.

The one Debrief plugin asks the model for the situational notes and for what the
turn taught about the person, and ``bio_profile`` files the latter in the Bio
Manager profile. The profile store stays in ``plugins/bio_manager``.
"""

import json
from types import SimpleNamespace
from typing import Any

import pytest

import plugins.bio_manager as bio_manager  # package shim rebinds to the module
from plugins.debrief.bio_profile import (
    merge_feelings,
    merge_information,
    new_events,
    new_items,
)
from plugins.debrief.debrief_situational_notes import DebriefSituationalNotesPlugin
from tests.test_debrief_situational_notes import _install as _install_notes


def test_new_items_drops_repeats_and_what_is_already_stored() -> None:
    assert new_items(
        ["Pizza", "pizza ", "  Sushi  ", "", "Ramen", "Udon"], ["sushi"], 2
    ) == ["Pizza", "Ramen"]
    assert new_items("tea", [], 3) == ["tea"]
    assert new_items(None, [], 3) == []


def test_new_events_keeps_new_summaries_only() -> None:
    stored = [{"date": "2025-09-10", "summary": "Got promoted"}]
    events = new_events(
        [
            {"date": "2026-05", "summary": "got promoted"},
            {"date": "2026-05", "summary": "Moved to Osaka"},
            "not an event",
            {"date": "2026", "summary": ""},
        ],
        stored,
        3,
    )
    assert events == [{"date": "2026-05", "summary": "Moved to Osaka"}]


def test_merge_information_keeps_the_base_and_rotates_old_facts() -> None:
    base = "Software developer."
    merged = merge_information(base, ["Lives in Kyoto.", "Has a cat."], 200)
    assert merged.splitlines() == [base, "Lives in Kyoto.", "Has a cat."]

    tight = merge_information(merged, ["Plays the violin."], 50)
    assert tight.splitlines()[0] == base
    assert "Plays the violin." in tight
    assert "Lives in Kyoto." not in tight

    # A fact that cannot fit beside the base is not filed, the base survives.
    assert merge_information(base, ["x" * 100], 50) == base


def test_a_feeling_of_a_known_type_takes_the_new_intensity() -> None:
    stored = [{"type": "fond", "intensity": 4}, {"type": "worried", "intensity": 2}]
    merged = merge_feelings(
        stored,
        [{"type": "Fond", "intensity": 8}, {"type": "amused", "intensity": "3"}],
    )
    assert merged == [
        {"type": "fond", "intensity": 8},
        {"type": "worried", "intensity": 2},
        {"type": "amused", "intensity": 3},
    ]
    # Nothing new, unreadable or out of shape: nothing to write.
    assert merge_feelings(stored, [{"type": "fond", "intensity": 4}]) is None
    assert merge_feelings(stored, [{"type": "two words", "intensity": 5}]) is None
    assert merge_feelings(stored, "fond") is None


def test_feelings_keep_only_the_most_recent_few() -> None:
    merged = merge_feelings(
        [{"type": f"t{i}", "intensity": 5} for i in range(5)],
        [{"type": "new", "intensity": 5}],
    )
    assert merged is not None and len(merged) == 5
    assert merged[-1]["type"] == "new"
    assert merged[0]["type"] == "t1"


class _Store:
    """In-memory stand-in for the bio table."""

    def __init__(self, profile: dict[str, Any] | None = None) -> None:
        self.profile = profile or {}
        self.writes: list[tuple[str, dict[str, Any]]] = []

    async def get(self, user_id: str) -> dict[str, Any]:
        return dict(self.profile)

    async def update(self, user_id: str, updates: dict[str, Any]) -> None:
        self.writes.append((user_id, updates))


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    llm_text: str,
    store: _Store,
    repository: Any | None = None,
) -> dict[str, Any]:
    calls = _install_notes(monkeypatch, llm_text=llm_text, repository=repository)
    monkeypatch.setattr(bio_manager, "_get_bio_full_async", store.get)
    monkeypatch.setattr(bio_manager, "replace_bio_fields", store.update)
    return calls


def _turn(user_id: Any = 42, **sender: Any) -> tuple[Any, dict[str, Any]]:
    message = SimpleNamespace(
        text="Mi chiamo Jay, faccio l'infermiere e adoro la pizza",
        chat_id=42,
        interface_path="telegram_bot/42",
        from_cortex=True,
        from_user=SimpleNamespace(id=user_id, username="jay", **sender),
    )
    context = {
        "from_cortex": True,
        "original_user_message": message.text,
        "llm_response_text": "Piacere Jay!",
        "interface_path": "telegram_bot/42",
    }
    return message, context


async def _run(message: Any, context: dict[str, Any]) -> Any:
    return await DebriefSituationalNotesPlugin().on_debrief(
        [], [], {}, context, message
    )


_ANSWER = (
    '{"notes": [], "bio": {"facts": ["Works as a nurse."], "likes": ["pizza"],'
    ' "not_likes": [], "known_as": ["Jay"], "past_events": [],'
    ' "feelings": [{"type": "fond", "intensity": 6}]},'
    ' "privacy": {"confidential": false}}'
)


@pytest.mark.asyncio
async def test_lasting_facts_reach_the_profile_of_the_sender(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store(
        {
            "information": "Likes games.",
            "likes": ["sushi"],
            "feelings": [{"type": "fond", "intensity": 3}],
        }
    )
    calls = _install(monkeypatch, llm_text=_ANSWER, store=store)

    assert await _run(*_turn()) is None

    assert len(store.writes) == 1
    user_id, updates = store.writes[0]
    assert user_id == "42"
    assert updates["information"].splitlines() == ["Likes games.", "Works as a nurse."]
    # A reviewed write stores the final value of each field it changes.
    assert updates["likes"] == ["sushi", "pizza"]
    assert updates["known_as"] == ["Jay"]
    assert updates["feelings"] == [{"type": "fond", "intensity": 6}]
    # One call: the stored profile is shown to the model in the same prompt that
    # asks for the notes, so it reports only what is new.
    assert calls["generated"] == 1
    prompt = calls["messages"][1]["content"]
    assert "Likes games." in prompt
    assert "persona feelings towards them: fond 3" in prompt
    assert "PROFILE" in calls["messages"][0]["content"]


@pytest.mark.asyncio
async def test_notes_and_profile_come_from_the_same_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_debrief_situational_notes import _RecordingRepository

    repo = _RecordingRepository()
    store = _Store()
    answer = (
        '{"notes": [{"note_type": "EVENT", "subject": "dentist",'
        ' "summary": "Dentist on 2026-09-12", "priority": 1, "confidence": 0.8,'
        ' "valid_until": "2026-09-12T00:00:00+00:00"}],'
        ' "bio": {"likes": ["pizza"]}}'
    )
    calls = _install(monkeypatch, llm_text=answer, store=store, repository=repo)

    await _run(*_turn())

    assert calls["generated"] == 1
    assert len(repo.notes) == 1
    assert store.writes[0][1] == {"likes": ["pizza"]}


@pytest.mark.asyncio
async def test_nothing_new_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store(
        {
            "information": "Works as a nurse.",
            "likes": ["Pizza"],
            "known_as": ["jay"],
            "feelings": [{"type": "fond", "intensity": 6}],
        }
    )
    _install(monkeypatch, llm_text=_ANSWER, store=store)

    await _run(*_turn())

    assert store.writes == []


@pytest.mark.asyncio
async def test_a_confidence_is_not_filed(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    answer = _ANSWER.replace('"confidential": false', '"confidential": true')
    _install(monkeypatch, llm_text=answer, store=store)

    await _run(*_turn())

    assert store.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("user_id", ["-1", "0", "0.0", "", None])
async def test_pseudo_users_get_no_profile(
    monkeypatch: pytest.MonkeyPatch, user_id: Any
) -> None:
    store = _Store()
    _install(monkeypatch, llm_text=_ANSWER, store=store)

    await _run(*_turn(user_id))

    assert store.writes == []


@pytest.mark.asyncio
async def test_a_bot_is_not_profiled(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    calls = _install(monkeypatch, llm_text=_ANSWER, store=store)

    await _run(*_turn(is_bot=True))

    assert store.writes == []
    # The profile section is not even asked for.
    assert "PROFILE" not in calls["messages"][0]["content"]


@pytest.mark.asyncio
async def test_bio_off_does_not_ask_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _Store()
    calls = _install(monkeypatch, llm_text=_ANSWER, store=store)
    monkeypatch.setattr(
        DebriefSituationalNotesPlugin, "_bio_enabled", staticmethod(lambda: False)
    )

    await _run(*_turn())

    assert store.writes == []
    assert "PROFILE" not in calls["messages"][0]["content"]


@pytest.mark.asyncio
async def test_a_turn_that_is_not_from_the_cortex_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    calls = _install(monkeypatch, llm_text=_ANSWER, store=store)
    message, context = _turn()
    message.from_cortex = False
    context["from_cortex"] = False

    await _run(message, context)

    assert calls["generated"] == 0
    assert store.writes == []


@pytest.mark.asyncio
async def test_a_write_that_fails_does_not_break_the_debrief(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store()
    _install(monkeypatch, llm_text=_ANSWER, store=store)

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr(bio_manager, "replace_bio_fields", broken)

    assert await _run(*_turn()) is None


async def _replace(
    monkeypatch: pytest.MonkeyPatch, fields: dict[str, Any], current: dict[str, Any]
) -> list[Any]:
    """Run the real ``replace_bio_fields`` against a canned stored profile."""
    written: list[Any] = []

    async def full(user_id: str) -> dict[str, Any]:
        return dict(current)

    async def noop(*_: Any, **__: Any) -> None:
        return None

    async def execute(query: str, params: tuple = ()) -> None:
        written.append(params)

    monkeypatch.setattr(bio_manager, "_get_bio_full_async", full)
    monkeypatch.setattr(bio_manager, "_ensure_user_exists_async", noop)
    monkeypatch.setattr(bio_manager, "_execute", execute)
    monkeypatch.setattr(bio_manager, "_get_db_type", lambda: "postgres")
    await bio_manager.replace_bio_fields("42", fields)
    return written


@pytest.mark.asyncio
async def test_replace_stores_the_fields_as_given_and_keeps_the_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = {
        "likes": ["sushi"],
        "information": "Software developer.",
        "update_count": 3,
        "last_update": "2026-01-01T00:00:00",
    }
    written = await _replace(monkeypatch, {"likes": ["pizza"]}, current)

    params = written[0]
    # The field is stored as given, not merged with what was there; the rest is kept.
    assert json.loads(params[2]) == ["pizza"]
    assert params[4] == "Software developer."
    # The persona's own bio_update is not locked out for an hour by this write.
    assert params[-2:] == ("2026-01-01T00:00:00", 3)


@pytest.mark.asyncio
async def test_replace_refuses_a_field_the_profile_does_not_have(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="unknown bio field"):
        await _replace(monkeypatch, {"password": "x"}, {})


@pytest.mark.asyncio
async def test_the_models_own_update_is_still_rate_limited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime

    async def full(user_id: str) -> dict[str, Any]:
        return {"likes": [], "last_update": datetime.utcnow().isoformat()}

    monkeypatch.setattr(bio_manager, "_get_bio_full_async", full)
    with pytest.raises(ValueError, match="too frequent"):
        await bio_manager._update_bio_fields_async("42", {"likes": ["pizza"]})
