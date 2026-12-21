"""The idle beat: when nobody is talking to her, a world whose body is a person in a room is TOLD what is around
her and asked what she wants to do.

No DB, no LLM, no game: the world is a stub.
"""

from __future__ import annotations


import asyncio


from types import SimpleNamespace


from typing import Any


import pytest


from core import vessel_beat


def _cfg(values: dict[str, Any]):
    def get(key: str, default: Any) -> Any:
        return values.get(key, default)

    return get


def test_idle_prompt_describes_and_asks_and_allows_doing_nothing() -> None:
    p = vessel_beat.build_idle_prompt("retroxr", "- a TV, 2 m")
    assert (
        "nobody is talking to you" in p
        and "- a TV, 2 m" in p
        and "What do you want to do?" in p
    )
    assert "stay where you are" in p, (
        "not acting is still a choice: she is never forced"
    )
    assert "nobody asked for it" in p, (
        "what she does is hers, not a task for a requester"
    )
    assert "must" not in p.lower(), "a description and a question, never an order"
    assert "(nothing you can make out)" in vessel_beat.build_idle_prompt(
        "retroxr", "  "
    )


def test_idle_beat_waits_for_the_interval_and_for_the_player_to_be_quiet() -> None:
    due = vessel_beat.idle_beat_due
    assert due(100, 0, 90, 0, 45) is True, "nobody has ever spoken, interval passed"
    assert due(100, 50, 90, 0, 45) is False, "too soon after the last beat"
    assert due(200, 0, 90, 190, 45) is False, (
        "a player spoke 10 s ago: the chat comes first"
    )
    assert due(300, 0, 90, 190, 45) is True, "110 s of quiet"
    assert due(200, 0, 90, 199, 0) is True, "a quiet window of 0 disables the deferral"


def test_idle_beat_config_is_clamped_and_defaults_on() -> None:
    assert vessel_beat.is_idle_beat_enabled(_cfg({})) is True
    assert (
        vessel_beat.is_idle_beat_enabled(_cfg({"VESSEL_IDLE_BEAT_ENABLED": False}))
        is False
    )
    assert vessel_beat.resolve_idle_interval(_cfg({})) == 40
    assert (
        vessel_beat.resolve_idle_interval(_cfg({"VESSEL_IDLE_BEAT_INTERVAL_SEC": 1}))
        == 20
    )
    assert (
        vessel_beat.resolve_idle_interval(
            _cfg({"VESSEL_IDLE_BEAT_INTERVAL_SEC": 10**6})
        )
        == 3600
    )
    assert vessel_beat.resolve_idle_quiet_sec(_cfg({})) == 45
    assert (
        vessel_beat.resolve_idle_quiet_sec(_cfg({"VESSEL_IDLE_BEAT_QUIET_SEC": -5}))
        == 0
    )


class _Conn:
    def __init__(self, idle: bool, text: str | None = "- a TV, 2 m") -> None:
        self.is_connected = True
        self.uses_idle_beat = idle
        self._text = text

    def describe_surroundings(self) -> str | None:
        return self._text


@pytest.fixture
def iface(monkeypatch: pytest.MonkeyPatch):
    from core import stats_registry, vessel_session_manager as vsm
    from core.vessel_registry import VESSEL_REGISTRY
    from interface.vessel_interface import VesselInterface

    from core import message_queue

    stats_registry.reset_for_tests()  # the auto pacing reads the statistics: each test starts from none
    # The engine's own clock is a global of the queue: a test that does not set it must not depend
    # on what an earlier test left in flight.
    monkeypatch.setattr(message_queue, "consumer_idle_seconds", lambda **_kw: 100.0)
    monkeypatch.setattr(vsm.vessel_session_manager, "has_active_session", lambda: True)
    monkeypatch.setattr(
        "interface.vessel_interface.get_vessel_session_manager",
        lambda: vsm.vessel_session_manager,
    )
    monkeypatch.setattr(VESSEL_REGISTRY, "_instances", {})
    vi = VesselInterface()
    sent: list[dict[str, Any]] = []

    async def enqueue(**kw: Any) -> None:
        sent.append(kw)

    monkeypatch.setattr(vi, "_enqueue_perception", enqueue)
    return vi, VESSEL_REGISTRY, sent


async def test_idle_beat_asks_what_she_wants_to_do(iface) -> None:
    vi, reg, sent = iface
    reg._instances["retroxr"] = _Conn(idle=True)
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1
    assert sent[0]["event_type"] == "idle_beat" and sent[0]["environment"] == "retroxr"
    assert (
        "- a TV, 2 m" in sent[0]["summary"]
        and "What do you want to do?" in sent[0]["summary"]
    )
    assert "allowed_actions" not in sent[0], (
        "nothing is restricted: she may do anything she really can"
    )
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1, "and not again until the interval has passed"


async def test_idle_beat_waits_until_the_engine_has_rested(
    iface, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn nobody asked for must not run while a person could be waiting: the engine must have been free for a
    few seconds (the queue's own clock), not merely 40 s since the last beat was ENQUEUED."""
    from core import message_queue

    vi, reg, sent = iface
    reg._instances["retroxr"] = _Conn(idle=True)
    monkeypatch.setattr(
        message_queue, "consumer_idle_seconds", lambda **_kw: 0.0
    )  # a turn in flight / queued
    await vi._maybe_run_idle_beat()
    assert sent == [], "a beat was started on a busy engine"
    monkeypatch.setattr(
        message_queue, "consumer_idle_seconds", lambda **_kw: 2.0
    )  # free, but only for 2 s of 3
    await vi._maybe_run_idle_beat()
    assert sent == [], "a beat was started before the engine had rested"
    monkeypatch.setattr(message_queue, "consumer_idle_seconds", lambda **_kw: 15.0)
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1


def test_the_queue_says_how_long_it_has_been_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core import message_queue as mq

    monkeypatch.setattr(mq, "_queue", None)
    monkeypatch.setattr(mq, "_in_flight_label", None)
    monkeypatch.setattr(mq, "_last_item_finished_at", None)
    assert mq.consumer_idle_seconds() == float("inf"), "never busy: nothing to wait for"
    monkeypatch.setattr(mq, "_in_flight_label", "chat x")
    assert mq.consumer_idle_seconds() == 0.0, "a turn in flight is busy"
    monkeypatch.setattr(mq, "_in_flight_label", None)
    mq._clear_item_in_flight()
    assert 0.0 <= mq.consumer_idle_seconds() < 5.0, "just finished: just rested"


async def test_idle_beat_yields_to_a_player_who_just_spoke(iface) -> None:
    vi, reg, sent = iface
    reg._instances["retroxr"] = _Conn(idle=True)
    vi._last_player_activity_at = asyncio.get_event_loop().time()
    await vi._maybe_run_idle_beat()
    assert sent == [], "a player's chat outranks and postpones it"


async def test_idle_beat_is_only_for_worlds_that_asked(iface) -> None:
    vi, reg, sent = iface
    reg._instances["minecraft"] = _Conn(idle=False)
    await vi._maybe_run_idle_beat()
    assert sent == []
    reg._instances.clear()
    reg._instances["retroxr"] = _Conn(idle=True, text=None)
    await vi._maybe_run_idle_beat()
    assert sent == [], "nothing to describe, nothing to ask"


async def test_an_idle_world_has_no_goal_beats(
    iface, monkeypatch: pytest.MonkeyPatch
) -> None:
    vi, reg, sent = iface
    reg._instances["retroxr"] = _Conn(idle=True)
    assert vi._uses_idle_beat("retroxr") is True
    reg._instances["minecraft"] = _Conn(idle=False)
    assert vi._uses_idle_beat("minecraft") is False
    assert vi._uses_idle_beat(None) is False


async def test_the_goal_beats_do_not_run_for_an_idle_world(
    iface, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even with autonomy switched on, a world that is asked what she wants gets no will,
    action, goal or reflection beat: those exist to push a bot toward a goal."""
    import interface.vessel_interface as vi_mod

    vi, reg, sent = iface

    class Conn(_Conn):
        async def get_world_state(self) -> Any:
            return SimpleNamespace(
                environment="retroxr",
                health=None,
                position=None,
                possible_actions=[],
                flags={},
                extra={"entities": []},
            )

    def get_value(key: str, default: Any = None, **kw: Any) -> Any:
        return {
            "VESSEL_AUTONOMY_ENABLED": True,
            "VESSEL_WILL_QUIET_SEC": 0,
            "VESSEL_REFLECTION_ENABLED": True,
        }.get(key, default)

    monkeypatch.setattr(vi_mod.config_registry, "get_value", get_value)
    reg._instances["retroxr"] = Conn(idle=True)
    for beat in (
        vi._maybe_run_will_beat,
        vi._maybe_run_action_beat,
        vi._maybe_run_goal_beat,
        vi._maybe_run_reflection,
    ):
        await beat()
    assert sent == []
    # the control: the same world without the opt-in DOES get a will beat
    reg._instances.clear()
    reg._instances["minecraft"] = Conn(idle=False)
    await vi._maybe_run_will_beat()
    assert [e["event_type"] for e in sent] == ["will_beat"], (
        "(the control: a goal-driven world still does)"
    )


@pytest.mark.asyncio
async def test_rift_priorities(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.message_queue as mq
    from tests.test_vessel_realtime import (
        _make_message,
        _patch_enqueue_hot_path,
        _semantic_priority,
    )

    put_items = _patch_enqueue_hot_path(monkeypatch, session_active=True)
    # What the idle beat enqueues: an ordinary vessel perception on the RetroXR world.
    await mq.enqueue(
        bot=None,
        message=_make_message("vessel/retroxr/den"),
        interface_id="vessel",
        skip_mention_check=True,
    )
    idle = _semantic_priority(put_items)
    # What a player typing to her enqueues.
    await mq.enqueue(
        bot=None,
        message=_make_message("vessel/retroxr/den", vessel_player_chat=True),
        interface_id="vessel",
        skip_mention_check=True,
    )
    chat = _semantic_priority(put_items)
    assert idle == mq.PRIORITY_AMBIENT and chat == mq.PRIORITY_HIGH
    assert chat > mq.PRIORITY_GENERAL > idle, (
        "her chat first, then ordinary chat, then her own idle turn"
    )
    assert idle > mq.PRIORITY_BACKGROUND and idle > mq.PRIORITY_LOW, (
        "the Vessel outranks G.R.I.L.L.O. and background work"
    )


def test_the_interval_is_quick_on_arrival_settles_stretches_and_springs_back() -> None:
    iv = vessel_beat.adaptive_idle_interval
    base, arrive, window, top = 40, 20, 180, 180
    assert iv(base, arrive, window, top, since_ready=30, idle_streak=0) == 20, (
        "just arrived: quick"
    )
    assert iv(base, arrive, window, top, since_ready=600, idle_streak=0) == 40, (
        "settled"
    )
    assert iv(base, arrive, window, top, since_ready=600, idle_streak=3) == 40, (
        "three quiet beats are free"
    )
    assert iv(base, arrive, window, top, since_ready=600, idle_streak=4) == 60, (
        "then it stretches"
    )
    assert iv(base, arrive, window, top, since_ready=600, idle_streak=5) == 90
    assert iv(base, arrive, window, top, since_ready=600, idle_streak=40) == top, (
        "never past the cap"
    )
    assert (
        iv(base, arrive, window, top, since_ready=600, idle_streak=6, novelty=True)
        == 20
    ), "a change around her brings the next ask forward, however quiet she has been"
    assert iv(15, 20, window, top, since_ready=0, idle_streak=0) == 15, (
        "the arrival pace is never slower than base"
    )


def test_the_idle_config_has_sane_clamps() -> None:
    assert vessel_beat.resolve_idle_arrival_interval(_cfg({})) == 20
    assert (
        vessel_beat.resolve_idle_arrival_interval(
            _cfg({"VESSEL_IDLE_BEAT_ARRIVAL_INTERVAL_SEC": 1})
        )
        == 10
    )
    assert vessel_beat.resolve_idle_arrival_window(_cfg({})) == 180
    assert vessel_beat.resolve_idle_max_interval(_cfg({})) == 180
    assert vessel_beat.resolve_idle_engine_rest_sec(_cfg({})) == 3
    assert (
        vessel_beat.resolve_idle_engine_rest_sec(
            _cfg({"VESSEL_IDLE_BEAT_ENGINE_REST_SEC": "x"})
        )
        == 3
    )


def test_the_idle_prompt_carries_facts_not_orders() -> None:
    p = vessel_beat.build_idle_prompt(
        "retroxr",
        "- a TV, 2 m",
        recent=[(240, "watch Game Boy Color"), (20, 'said "hi"')],
        still_seconds=420,
        changes=["a NES was put down near you"],
    )
    assert "Since you last looked, this changed:\n- a NES was put down near you" in p
    assert "- 4 min ago: watch Game Boy Color" in p and '- 20 s ago: said "hi"' in p
    assert "standing still for 7 minutes" in p
    assert "You have not done anything yet." not in p
    fresh = vessel_beat.build_idle_prompt(
        "retroxr", "- a TV, 2 m", recent=[], still_seconds=5
    )
    assert "You have not done anything yet." in fresh
    assert "standing still" not in fresh, "five seconds is not worth saying"
    bare = vessel_beat.build_idle_prompt("retroxr", "- a TV, 2 m")
    assert "What you did lately" not in bare and "Since you last looked" not in bare


class _Ready(_Conn):
    """A connector with a readiness clock and a journal she can add to."""

    def __init__(self, ready: float | None, text: str | None = "- a TV, 2 m") -> None:
        super().__init__(idle=True, text=text)
        self.ready = ready
        self.journal: list[tuple[float, str]] = []

    def idle_ready_since(self) -> float | None:
        return self.ready

    def idle_journal(self) -> list[tuple[float, str]]:
        return list(self.journal)


@pytest.fixture
def rested(monkeypatch: pytest.MonkeyPatch):
    """The engine has been free for a long time (and can be told otherwise)."""
    from core import message_queue

    state = {"free": 100.0}
    monkeypatch.setattr(
        message_queue, "consumer_idle_seconds", lambda **_kw: state["free"]
    )
    return state


async def test_no_beat_before_she_is_out_and_the_first_one_waits_the_arrival_pace(
    iface, rested
) -> None:
    vi, reg, sent = iface
    conn = _Ready(ready=None)
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    assert sent == [], "still in the capsule: nothing to ask"
    now = asyncio.get_event_loop().time()
    conn.ready = now - 5
    await vi._maybe_run_idle_beat()
    assert sent == [], (
        "5 s out of 20: too soon (it used to ask in the same second as the connect)"
    )
    conn.ready = now - 25
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1 and "- a TV, 2 m" in sent[0]["summary"]


async def test_a_beat_that_ends_in_nothing_stretches_the_next_and_an_action_resets_it(
    iface, rested
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Ready(ready=now - 10_000)  # long settled: the interval is 40 s
    reg._instances["retroxr"] = conn
    streaks: list[int] = []
    for n in range(6):
        vi._last_idle_beat_at = now - 10_000 + n  # long ago: due now
        await vi._maybe_run_idle_beat()
        assert len(sent) == n + 1
        streaks.append(vi._idle_streak)
        # its turn ends (the engine is free), and she did nothing
        await vi._maybe_run_idle_beat()
    assert streaks == [0, 1, 2, 3, 4, 5], streaks
    vi._idle_streak = 5
    vi._last_idle_beat_at = (
        now - 70
    )  # 70 s ago: past 40, short of the 90 that streak 5 asks
    before = len(sent)
    await vi._maybe_run_idle_beat()
    assert len(sent) == before, "five quiet beats in a row: it asks less often"
    conn.journal.append((asyncio.get_event_loop().time(), "inspect TV"))
    vi._idle_pending = True
    vi._last_idle_beat_at = now - 70
    conn.journal[-1] = (now - 60, "inspect TV")
    await vi._maybe_run_idle_beat()
    assert vi._idle_streak == 0, (
        "she did something after the last ask: the pace is back"
    )
    assert len(sent) == before + 1


async def test_the_prompt_says_what_she_did_and_how_long_she_has_been_still(
    iface, rested
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Ready(ready=now - 10_000)
    conn.journal = [(now - 500, "watch Game Boy Color")]
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    assert "- 8 min ago: watch Game Boy Color" in sent[0]["summary"]
    assert "standing still for 8 minutes" in sent[0]["summary"]


async def test_a_change_around_her_brings_the_ask_forward_and_is_told(
    iface, rested, monkeypatch: pytest.MonkeyPatch
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Ready(ready=now - 10_000)
    reg._instances["retroxr"] = conn
    vi._idle_seen_ready = conn.ready  # the arrival is already behind us
    vi._idle_streak = 6  # a long run of nothing: the interval is stretched
    vi._last_idle_beat_at = now - 30
    await vi._maybe_run_idle_beat()
    assert sent == [], "30 s after the last ask with a stretched interval: nothing yet"

    # the REAL event path, with the database stubbed out: the hook must sit before the salience filter, which
    # drops nearly every sighting (rate limit), or a change would never count
    class _Manager:
        async def start_session(self, *a: Any, **k: Any) -> str:
            return "s1"

        async def record_experience(self, *a: Any, **k: Any) -> None:
            pass

    async def no_log(*a: Any, **k: Any) -> None:
        pass

    monkeypatch.setattr(
        "interface.vessel_interface.get_vessel_session_manager", lambda: _Manager()
    )
    monkeypatch.setattr(vi, "_log_activity", no_log)
    monkeypatch.setattr(vi, "_is_salient", lambda *a, **k: False)
    await vi.on_world_event("retroxr", "sighting", "a NES was put down near you")
    assert vi._idle_novelty == ["a NES was put down near you"], (
        "counted although it was not salient"
    )
    monkeypatch.setattr(
        "interface.vessel_interface.get_vessel_session_manager",
        lambda: SimpleNamespace(has_active_session=lambda: True),
    )
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1 and "- a NES was put down near you" in sent[0]["summary"]
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1
    assert vi._idle_novelty == [], "told once"


async def test_a_new_arrival_starts_the_clock_and_the_streak_again(
    iface, rested
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Ready(ready=now - 10_000)
    reg._instances["retroxr"] = conn
    vi._idle_streak = 9
    await vi._maybe_run_idle_beat()
    conn.ready = now - 1  # a second session in the same process
    await vi._maybe_run_idle_beat()
    assert vi._idle_streak == 0 and vi._idle_pending is False
    assert len(sent) == 1, "and the new arrival is not asked in its first second"


async def test_a_player_who_cut_the_beat_short_does_not_count_against_her(
    iface, rested
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Ready(ready=now - 10_000)
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1
    vi._last_player_activity_at = asyncio.get_event_loop().time() + 1
    await vi._maybe_run_idle_beat()
    assert vi._idle_streak == 0 and vi._idle_pending is False


async def test_every_reason_for_holding_a_beat_is_logged(
    iface, rested, caplog: pytest.LogCaptureFixture
) -> None:
    vi, reg, sent = iface
    logged: list[str] = []
    import interface.vessel_interface as vi_mod

    orig = vi_mod.log_info
    vi_mod.log_info = lambda m, *a, **k: logged.append(str(m))
    try:
        reg._instances["retroxr"] = _Ready(ready=None)
        await vi._maybe_run_idle_beat()
        now = asyncio.get_event_loop().time()
        reg._instances["retroxr"] = _Ready(ready=now - 10_000)
        rested["free"] = 2.0
        await vi._maybe_run_idle_beat()
    finally:
        vi_mod.log_info = orig
    assert any("Idle beat held (not_ready)" in m for m in logged), logged
    assert any(
        "Idle beat held (engine_busy)" in m and "2s of the 3s" in m for m in logged
    ), logged


class _FakeGoals:
    """Stands in for plugins.goals.goals (a database)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self.active: dict[str, Any] | None = None

    async def set_goal(self, description: str, *a: Any, **kw: Any) -> dict[str, Any]:
        self.calls.append(("set", (description, *a), kw))
        self.active = {"description": description, "note": kw.get("note")}
        return {"status": "ok", "message": "goal set"}

    async def update_active_goal(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(("update", (), kw))
        return {"status": "ok", "message": "goal updated"}

    async def get_active_goal(self, **kw: Any) -> dict[str, Any] | None:
        self.calls.append(("get", (), kw))
        return self.active


@pytest.fixture
def goals(monkeypatch: pytest.MonkeyPatch) -> _FakeGoals:
    import importlib

    store = importlib.import_module("plugins.goals.goals")
    fake = _FakeGoals()
    monkeypatch.setattr(store, "set_goal", fake.set_goal)
    monkeypatch.setattr(store, "update_active_goal", fake.update_active_goal)
    monkeypatch.setattr(store, "get_active_goal", fake.get_active_goal)
    return fake


def test_the_idle_prompt_offers_her_aim_back_as_hers() -> None:
    with_aim = vessel_beat.build_idle_prompt(
        "retroxr",
        "- a TV, 2 m",
        intention={
            "description": "watch the whole of Sonic",
            "note": "got to the second zone",
        },
    )
    assert "your own aim: watch the whole of Sonic" in with_aim
    assert "Your last note on it: got to the second zone" in with_aim
    assert (
        "vessel_retroxr_update_goal" in with_aim
        and "vessel_retroxr_set_goal" in with_aim
    )
    assert "must" not in with_aim.lower()
    without = vessel_beat.build_idle_prompt("retroxr", "- a TV, 2 m")
    assert "You have no aim of your own at the moment." in without
    assert "Nobody assigns it." in without and "must" not in without.lower()
    assert "your own aim:" not in without


async def test_the_beat_hands_her_current_aim_to_the_prompt(iface, rested) -> None:
    vi, reg, sent = iface

    class Conn(_Ready):
        async def idle_intention(self) -> dict[str, Any]:
            return {"description": "tidy the shelf", "note": None}

    now = asyncio.get_event_loop().time()
    reg._instances["retroxr"] = Conn(ready=now - 10_000)
    await vi._maybe_run_idle_beat()
    assert "your own aim: tidy the shelf" in sent[0]["summary"]


async def test_a_store_that_fails_does_not_stop_the_beat(iface, rested) -> None:
    vi, reg, sent = iface

    class Conn(_Ready):
        async def idle_intention(self) -> dict[str, Any]:
            raise RuntimeError("database gone")

    now = asyncio.get_event_loop().time()
    reg._instances["retroxr"] = Conn(ready=now - 10_000)
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1 and "You have no aim of your own" in sent[0]["summary"]


class _Walker(_Ready):
    def __init__(self, ready: float | None) -> None:
        super().__init__(ready)
        self.explores = True
        self.busy = False
        self.budget: float | None = None

    def idle_busy(self) -> bool:
        return self.busy

    def set_explore_budget(self, seconds: float) -> None:
        self.budget = seconds


async def test_a_walk_is_sized_to_the_next_prompt(iface, rested) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Walker(ready=now - 10_000)
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1
    # interval 40 s (settled) + a turn that has not been measured yet (the 25 s guess)
    assert conn.budget == pytest.approx(65.0, abs=0.5), conn.budget


async def test_how_long_a_turn_takes_is_measured_and_the_next_walk_follows_it(
    iface, rested
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Walker(ready=now - 10_000)
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    # the turn took 12 s: the engine became free 12 s after the ask, and has been free for 15 s of the 27 since
    vi._last_idle_beat_at = now - 27
    rested["free"] = 15.0
    await vi._maybe_run_idle_beat()
    assert vi._turn_latency.samples == 1 and 11.0 < vi._turn_latency.value() < 13.0, (
        vi._turn_latency.value()
    )
    vi._last_idle_beat_at = 0.0
    vi._idle_turn_done_at = 0.0  # the interval counts from the end of the last turn: forget it to be due again
    await vi._maybe_run_idle_beat()
    assert conn.budget == pytest.approx(40.0 + vi._turn_latency.value(), abs=0.5)


async def test_no_beat_while_a_walk_is_going_its_result_is_the_next_prompt(
    iface, rested, caplog
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Walker(ready=now - 10_000)
    conn.busy = True
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    assert sent == [], "she is on a walk"
    conn.busy = False
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1


async def test_the_end_of_a_walk_counts_as_the_beat_it_replaces(
    iface, rested, monkeypatch: pytest.MonkeyPatch
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Walker(ready=now - 10_000)
    reg._instances["retroxr"] = conn

    class _Manager:
        async def start_session(self, *a: Any, **k: Any) -> str:
            return "s1"

        async def record_experience(self, *a: Any, **k: Any) -> None:
            pass

    async def no_log(*a: Any, **k: Any) -> None:
        pass

    monkeypatch.setattr(
        "interface.vessel_interface.get_vessel_session_manager", lambda: _Manager()
    )
    monkeypatch.setattr(vi, "_log_activity", no_log)
    monkeypatch.setattr(vi, "_is_salient", lambda *a, **k: False)
    vi._last_idle_beat_at = now - 500
    vi._idle_pending = False
    await vi.on_world_event("retroxr", "explore_done", "You went for a walk")
    assert (
        vi._idle_pending is True
        and now - 5 < vi._last_idle_beat_at <= asyncio.get_event_loop().time()
    )
    await vi.on_world_event("retroxr", "chat", "someone said hi")
    assert vi._last_idle_beat_at >= now - 5, "only a *_done does it"


class _Body(_Ready):
    """A connector whose body can be busy (``eta``: None unknown, 0.0 done, else seconds to go)."""

    def __init__(self, ready: float | None) -> None:
        super().__init__(ready)
        self.eta: float | None = 0.0
        self.settled_since = 0.0
        self.starts: list[float] = []

    def idle_body_eta(self) -> float | None:
        return self.eta

    def idle_settled_since(self) -> float:
        return self.settled_since

    def idle_act_starts(self) -> list[float]:
        return list(self.starts)


async def test_a_turn_longer_than_the_interval_is_not_followed_at_once(
    iface, rested
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Body(ready=now - 10_000)
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1
    # The turn took 70 s (longer than the 40 s interval) and ended 2 s ago, having done something.
    vi._last_idle_beat_at = now - 72
    conn.starts = [now - 50]
    conn.journal = [(now - 30, "emote wave")]
    rested["free"] = 2.0
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1, (
        "the beat's start was 72 s ago, but she finished 2 s ago: not due"
    )
    assert vi._idle_acted_last is False, "the outcome waits for the engine to rest 3 s"
    rested["free"] = 4.0
    await vi._maybe_run_idle_beat()
    assert vi._idle_acted_last is True
    assert len(sent) == 1, (
        "acted: the wait is the short gap (10 s without measurements), counted from the turn's end"
    )
    vi._idle_turn_done_at = now - 11
    rested["free"] = 11.0
    await vi._maybe_run_idle_beat()
    assert len(sent) == 2


async def test_no_beat_while_her_body_is_still_busy_unless_it_will_be_done_in_time(
    iface, rested
) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Body(ready=now - 10_000)
    conn.eta = None  # busy, end unknown
    reg._instances["retroxr"] = conn
    await vi._maybe_run_idle_beat()
    assert sent == [], "a clip is still playing"
    conn.eta = (
        30.0  # no measured lead (the first verb's time is unknown): wait for the body
    )
    await vi._maybe_run_idle_beat()
    assert sent == []
    conn.eta = 0.0
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1


async def test_the_lead_lets_a_beat_go_out_just_before_her_body_is_done(
    iface, rested
) -> None:
    from core import stats_registry

    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    conn = _Body(ready=now - 10_000)
    reg._instances["retroxr"] = conn
    for _ in range(
        6
    ):  # six measured beats: the turn takes 40 s, its first verb 20 s after the ask
        stats_registry.observe("beat.ask_to_turn_done", 40.0)
        stats_registry.observe("beat.ask_to_first_verb", 20.0)
    conn.eta = 30.0
    await vi._maybe_run_idle_beat()
    assert sent == [], "30 s to go, the first verb would come in 20 s"
    conn.eta = 15.0
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1, "done in 15 s, before the model can answer: ask now"


async def test_no_beat_while_a_turn_of_this_world_already_waits_in_the_queue(
    iface, rested, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core import message_queue

    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    reg._instances["retroxr"] = _Body(ready=now - 10_000)
    waiting = [
        {"interface_path": "vessel/retroxr/root"},
        {"interface_path": "telegram_bot/1"},
    ]
    monkeypatch.setattr(message_queue, "snapshot_queue", lambda limit=500: waiting)
    await vi._maybe_run_idle_beat()
    assert sent == [], "her own turn is already waiting"
    waiting[:] = [{"interface_path": "telegram_bot/1"}]
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1, "another world's queue is not hers"


async def test_the_scheduler_sleeps_until_the_next_beat_is_due(iface, rested) -> None:
    vi, reg, sent = iface
    now = asyncio.get_event_loop().time()
    reg._instances["retroxr"] = _Body(ready=now - 10_000)
    await vi._maybe_run_idle_beat()
    assert len(sent) == 1
    rested["free"] = 100.0
    await (
        vi._maybe_run_idle_beat()
    )  # the outcome is read: nothing happened, the next one falls due in 40 s
    assert vi._idle_due_at is not None
    wake = vi._resolve_tick_sec()
    assert 1.0 <= wake <= 10.0, wake
    vi._idle_waiting = True
    assert vi._resolve_tick_sec() == vessel_beat.POLL_WAITING_SEC


async def test_a_motor_world_keeps_the_motor_cadence(iface, rested) -> None:
    vi, reg, sent = iface
    reg._instances["minecraft"] = SimpleNamespace(
        is_connected=True, uses_idle_beat=False
    )
    assert vi._resolve_tick_sec() == max(vi._MIN_TICK_SEC, min(vi._TICK_SEC, 3.0))
