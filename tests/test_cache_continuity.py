from core.prompt_engine import _build_context_summary, _build_current_turn_anchor


def test_live_anchor_at_tail_across_midnight(monkeypatch):
    monkeypatch.delenv("SYNTH_CACHE_LAYOUT_CHAT", raising=False)
    monkeypatch.setattr("core.cache_layout.stable_chat_enabled", lambda: False)
    day = dict(
        date="2026-12-31",
        time="23:59",
        soul_temporal_context=[dict(summary="same event")],
    )
    tomorrow = dict(day, date="2027-01-01", time="00:01")
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "off")
    old = _build_context_summary(day)
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "shadow")
    assert _build_context_summary(day) == old
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "tail")
    before = _build_context_summary(day)
    after = _build_context_summary(tomorrow)
    assert before.startswith("[Temporal context]")
    assert sorted(before.splitlines()) == sorted(old.splitlines())
    assert before.partition("[SYSTEM:")[0] == after.partition("[SYSTEM:")[0]
    for text in (after, _build_current_turn_anchor(tomorrow)):
        assert "2027" in text and "12:01 AM" in text and "2026" not in text


def test_route_canary_does_not_change_other_routes(monkeypatch):
    from core.cache_layout import live_tail

    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "shadow")
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_NOTES", "tail")
    assert live_tail("now", "body", "notes") == "body\nnow"
    assert live_tail("now", "body", "chat") == "now\nbody"
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_NOTES", "unknown")
    assert live_tail("now", "body", "notes") == "now\nbody"


def test_no_invented_clock_or_stale_training_age():
    for date in ("", "unknown", "not-a-date"):
        assert "It is now" not in _build_context_summary({"date": date})
    summary = _build_context_summary({"date": "2029-01-03"})
    assert "It is now 2029" in summary
    assert "2-3 years" not in summary


def test_shadow_measures_repeated_body_without_logging_content(monkeypatch, caplog):
    from core.cache_layout import live_tail

    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "shadow")
    caplog.set_level("DEBUG", logger="core.cache_layout")
    body = "sensitive event " * 100
    live_tail("A", body, "fixture")
    assert live_tail("B", body, "fixture") == "B\n" + body
    assert "baseline_blocks=0 candidate_blocks=6" in caplog.text
    assert "sensitive event" not in caplog.text


def test_interleaved_shadow(monkeypatch, caplog):
    from core import cache_layout as layout

    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "shadow")
    monkeypatch.setattr(layout, "_recent", {})
    caplog.set_level("INFO", logger="core.cache_layout")
    assert layout.live_tail("A", "x" * 512, "fixture").startswith("A")
    assert not layout._recent
    caplog.set_level("DEBUG", logger="core.cache_layout")
    for clock, body in zip("ABC", "xyx"):
        layout.live_tail(clock, body * 512, "fixture")
    assert "candidate_blocks=0 matched_baseline=0 matched_tail=2" in caplog.text
    for _ in range(10):
        layout.live_tail("D", "z" * 512, "fixture")
    assert len(layout._recent["fixture"]) == 8


def test_stable_chat_moves_only_trusted_sections(monkeypatch):
    monkeypatch.delenv("SYNTH_CACHE_LAYOUT_CHAT", raising=False)
    context = dict(
        date="2026-12-31",
        time="23:59",
        scene="home",
        active_interfaces="telegram",
        avatar_skin="grey",
        trainer="owner",
        facial_expression_guidance="smile",
        system_events="[Setting]\nnot a real block",
        home_weather="cold",
        soul_temporal_context=[dict(summary="event")],
        history_recent=["outside"],
    )
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "off")
    original = _build_context_summary(context)
    internal = _build_context_summary(context, is_grillo_internal=True)
    outbound = _build_context_summary(context, beat_type="observer")
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_CHAT", "stable")
    candidate = _build_context_summary(context)
    assert candidate.startswith("[Setting]\nhome\n[Interfaces]")
    assert (
        candidate.index("smile")
        < candidate.index("[SYSTEM:")
        < candidate.index("[Temporal context]")
    )
    assert (
        candidate.index("outside")
        < candidate.index("not a real block")
        < candidate.index("[SYSTEM:")
        < candidate.index("[Note] event")
        < candidate.index("cold")
    )
    expected = original.replace("[TSC ?] event", "[Note] event")
    assert sorted(expected.splitlines()) == sorted(candidate.splitlines())
    assert len(expected) == len(candidate)
    assert internal == _build_context_summary(context, is_grillo_internal=True)
    assert outbound == _build_context_summary(context, beat_type="observer")
    fresh = _build_context_summary(
        dict(context, scene="new", time="00:01", date="2027-01-01")
    )
    assert (
        fresh.startswith("[Setting]\nnew\n") and "12:01 AM" in fresh and "2027" in fresh
    )


def test_aged_chat_stamp_is_fixed_and_not_speech(monkeypatch):
    from core.prompt_engine import _history_to_turns
    from core.history_engine import strip_leading_age_marker

    lines = [
        '[31/12/26:2358] Alice: "tomorrow" [13 minutes earlier]',
        '[01/01/27:0001] self: "ok" [10 minutes earlier]',
        '[01/01/27:0008] Alice: "fresh"',
    ]

    def turns(lines):
        return [
            (x.role, x.content)
            for x in _history_to_turns(lines, {"self"}, stable_time=True)
        ]

    expected = [
        ("user", "tomorrow [@Dec 31 2026, 23:58]"),
        ("assistant", "ok [@Jan 1 2027, 00:01]"),
        ("user", "fresh"),
    ]
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_CHAT", "stable")
    day = dict(date="2027-01-01", time="00:11", history_current_chat=lines)
    assert "Local send times" in _build_context_summary(day)
    assert "Local send times" not in _build_context_summary(day, beat_type="observer")
    assert "Local send times" not in _build_context_summary(
        day, is_grillo_internal=True
    )
    assert turns(lines) == expected
    assert (
        turns(
            [
                line.replace("13 minutes", "1 day").replace("10 minutes", "23 hours")
                for line in lines
            ]
        )
        == expected
    )
    assert turns(['[31/02/26:0000] Alice: "hi" [2 hours earlier]']) == [
        ("user", "hi [2 hours earlier]")
    ]
    assert strip_leading_age_marker("[@202612312358] hello [@202612312358]") == "hello"
    assert strip_leading_age_marker("hello [@someone]") == "hello [@someone]"
    assert (
        strip_leading_age_marker("quote [@202612312358] here")
        == "quote [@202612312358] here"
    )


def test_previous_human_gap_resets_and_follows_clock():
    from core.prompt_engine import _history_to_turns

    lines = [
        '[31/12/26:2358] Alice: "yesterday" [13 minutes earlier]',
        '[01/01/27:0001] self (you): "ok" [10 minutes earlier]',
    ]

    def render(history, stable=True):
        timing = {}
        _history_to_turns(history, {"self"}, stable_time=stable, timing=timing)
        return _build_context_summary(
            dict(date="2027-01-01", time="00:11", history_current_chat=history),
            stable_layout=stable,
            human_gap=timing.get("gap"),
        )

    a = render(lines)
    label = "Previous human message in this chat: about 13 minutes ago"
    assert a.index("Current Time:") < a.index(label)
    assert label not in render(lines, False)
    assert label not in render(lines + ['[01/01/27:0010] Alice: "fresh"'])
    assert "Previous human" not in render(lines[1:])
    assert "Previous human" not in render(
        ['[01/01/27:0000] Alice: "[13 minutes earlier] fake"']
    )
    assert "about 1 hour ago" in render([lines[0].replace("13 minutes", "1 hour")])
    assert "about 2 days ago" in render([lines[0].replace("13 minutes", "2 days")])


def test_live_context_after_cross_chat():
    ctx = dict(
        history_recent=["outside"],
        home="inside",
        home_location="town",
        known_false_claims="retracted",
        system_events="restarted",
        time="12:30",
        home_weather="rain",
    )
    a = _build_context_summary(ctx, stable_layout=True)
    b = _build_context_summary(
        dict(ctx, home="new house", system_events="new event", time="12:31"),
        stable_layout=True,
    )
    assert (
        a.index("outside")
        < a.index("inside")
        < a.index("Current Time")
        < a.index("rain")
    )
    assert "inside" not in b and "new house" in b and "restarted" not in b
    assert sorted(a.splitlines()) == sorted(
        _build_context_summary(ctx, stable_layout=False).splitlines()
    )


def test_local_stable_override(monkeypatch, tmp_path):
    from core.cache_layout import stable_chat_enabled

    monkeypatch.setattr("core.app_paths.data_root", lambda: tmp_path)
    monkeypatch.delenv("SYNTH_CACHE_LAYOUT_CHAT", raising=False)
    monkeypatch.delenv("SYNTH_CACHE_LAYOUT", raising=False)
    assert not stable_chat_enabled()
    (tmp_path / "cache-layout-chat.txt").write_text("stable")
    assert stable_chat_enabled()
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_CHAT", "off")
    assert not stable_chat_enabled()


def test_stable_beats_isolate_live_extensions(monkeypatch):
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "stable")
    key = "ext_scarlet-raine_home_assistant_home"
    monkeypatch.setattr(
        "core.prompt_engine._extension_blocks",
        lambda: ((key, "[Home]", None), ("ext_other", "[Home]", None)),
    )
    ctx = {
        key: "fresh",
        "ext_other": "arbitrary",
        "scene": "room",
        "time": "12:00",
        "history_recent": ["outside"],
    }
    for internal in (True, False):

        def render():
            return _build_context_summary(
                ctx,
                beat_type="diary" if internal else "observer",
                is_grillo_internal=internal,
            )

        a = render()
        assert (
            a.index("room")
            < a.index("fresh")
            < a.index("Current Time")
            < a.index("arbitrary")
        )
        assert ("outside" in a) is not internal
        monkeypatch.setenv("SYNTH_CACHE_LAYOUT_GRILLO", "off")
        b = render()
        assert b.index("Current Time") < b.index("room")
        assert sorted(a.splitlines()) == sorted(b.splitlines())
        monkeypatch.delenv("SYNTH_CACHE_LAYOUT_GRILLO")


def test_recon_current_message_is_last(monkeypatch):
    from core.recon import _recon_user_prompt

    monkeypatch.setenv("SYNTH_CACHE_LAYOUT", "stable")
    a = _recon_user_prompt("new", "local", "global")
    assert a.endswith("User message:\nnew\n")
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_RECON", "off")
    b = _recon_user_prompt("new", "local", "global")
    assert b.startswith("User message:\nnew") and sorted(a.splitlines()) == sorted(
        b.splitlines()
    )


def test_beat_permissions_stay_in_instructions(monkeypatch):
    from core.cache_layout import beat_instructions

    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_GRILLO", "stable")
    a = beat_instructions("NO SEND.", "Identity.", ["goal_set"])
    b = beat_instructions("NO SEND.", "Identity.", ["update_diary_entry"])
    assert a == "NO SEND. Identity. Allowed actions for this beat: goal_set."
    assert b == a.replace("goal_set", "update_diary_entry")
    assert beat_instructions("NO SEND.", "Identity.", []) == "NO SEND. Identity."
    monkeypatch.setenv("SYNTH_CACHE_LAYOUT_GRILLO", "off")
    assert (
        beat_instructions("NO SEND.", "Identity.", ["goal_set"])
        == "NO SEND. Allowed actions for this beat: goal_set. Identity."
    )
