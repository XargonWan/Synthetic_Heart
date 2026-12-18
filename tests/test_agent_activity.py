"""The Agent panel can say what a task is doing, and the loop waits behind people's messages."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core import agent_activity
from core.agent_core import AgentLoopManager, _brief_args
from core.llm_priority import background_llm


@pytest.fixture(autouse=True)
def _empty_registry() -> Any:
    agent_activity._entries.clear()
    yield
    agent_activity._entries.clear()


@pytest.mark.asyncio
async def test_a_live_loop_reports_its_phase_and_a_finished_one_does_not() -> None:
    reported: list[dict[str, Any] | None] = []

    async def loop() -> None:
        agent_activity.set_phase(
            7, agent_activity.THINKING, "x", iteration=2, max_iterations=5
        )
        reported.append(agent_activity.get_activity(7))
        agent_activity.set_phase(7, agent_activity.TOOL, "agent_run_shell cmd=ls")
        reported.append(agent_activity.get_activity(7))

    await asyncio.create_task(loop())
    first, second = reported
    assert first is not None and first["phase"] == "thinking"
    assert first["iteration"] == 2 and first["max_iterations"] == 5
    # a later phase without a step number keeps the one already known
    assert second is not None and second["phase"] == "tool" and second["iteration"] == 2
    assert second["detail"] == "agent_run_shell cmd=ls"
    # the loop task is over: nothing is running this task any more
    assert agent_activity.get_activity(7) is None


def test_nothing_is_reported_for_an_unknown_task_or_without_an_id() -> None:
    assert agent_activity.get_activity(123) is None
    assert agent_activity.get_activity(None) is None
    agent_activity.set_phase(None, agent_activity.THINKING)  # must not raise
    assert not agent_activity._entries


@pytest.mark.asyncio
async def test_the_registry_stays_bounded() -> None:
    async def many() -> None:
        for task_id in range(agent_activity._MAX_ENTRIES + 25):
            agent_activity.set_phase(task_id, agent_activity.THINKING)
        assert len(agent_activity._entries) <= agent_activity._MAX_ENTRIES

    await asyncio.create_task(many())


def test_the_arguments_are_shown_in_one_short_line() -> None:
    line = _brief_args(
        {"command": "ls\n   -la  /tmp", "n": 3, "long": "x" * 500, "a": 1, "b": 2}
    )
    assert "\n" not in line and "command=ls -la /tmp" in line and "n=3" in line
    assert len(line) < 300 and "b=2" not in line  # only the first four
    assert _brief_args(None) == "" and _brief_args({}) == ""


@pytest.mark.asyncio
async def test_a_model_call_of_the_loop_goes_after_a_message_and_the_wait_is_credited() -> (
    None
):
    from core import plugin_instance

    manager = AgentLoopManager()
    order: list[str] = []
    credit = [0.0]
    holding, let_go = asyncio.Event(), asyncio.Event()

    async def holder() -> None:
        async with plugin_instance._llm_chain_lease():
            holding.set()
            await let_go.wait()

    async def message() -> None:
        async with plugin_instance._llm_chain_lease():
            order.append("message")
            await asyncio.sleep(0.02)

    async def model_call() -> str:
        order.append("agent")
        return "answer"

    @background_llm
    async def agent_step() -> str:
        return await manager._in_model_slot(
            model_call,
            task_id=11,
            iteration=1,
            max_iterations=3,
            timeout=5,
            credit=credit,
        )

    held = asyncio.create_task(holder())
    await holding.wait()
    step = asyncio.create_task(agent_step())
    for _ in range(5):
        await asyncio.sleep(0)
    waiting = agent_activity.get_activity(11)
    assert waiting is not None and waiting["phase"] == "waiting"
    chat = asyncio.create_task(message())
    for _ in range(5):
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)  # time spent queued
    let_go.set()
    await held
    assert await step == "answer"
    await chat
    assert order == ["message", "agent"]
    assert credit[0] >= 0.05  # the loop's budget is not charged for the queue


@pytest.mark.asyncio
async def test_the_call_itself_keeps_its_own_timeout() -> None:
    manager = AgentLoopManager()

    async def never() -> str:
        await asyncio.sleep(30)
        return "late"

    with pytest.raises(asyncio.TimeoutError):
        await manager._in_model_slot(
            never,
            task_id=None,
            iteration=1,
            max_iterations=1,
            timeout=0.05,
            credit=[0.0],
        )
    # and the lease is free again afterwards
    from core import plugin_instance

    assert not plugin_instance._llm_chain_lock.locked()


def test_the_panel_calls_a_running_task_with_no_loop_stalled() -> None:
    from core.webui import WebUI

    stalled = WebUI._agent_task_liveness(5, "running")
    assert stalled == {"activity": None, "stalled": True}
    assert WebUI._agent_task_liveness(5, "failed") == {
        "activity": None,
        "stalled": False,
    }
    assert WebUI._agent_task_liveness(5, "completed") == {
        "activity": None,
        "stalled": False,
    }


@pytest.mark.asyncio
async def test_the_panel_shows_what_a_live_loop_is_doing() -> None:
    from core.webui import WebUI

    seen: list[dict[str, Any]] = []

    async def loop() -> None:
        agent_activity.set_phase(
            9,
            agent_activity.TOOL,
            "agent_read_file path=/x",
            iteration=1,
            max_iterations=4,
        )
        seen.append(WebUI._agent_task_liveness(9, "running"))

    await asyncio.create_task(loop())
    live = seen[0]
    assert live["stalled"] is False and live["activity"]["phase"] == "tool"
    assert live["activity"]["detail"] == "agent_read_file path=/x"


@pytest.mark.asyncio
async def test_clearing_failed_tasks_deletes_only_failed_ones(monkeypatch: Any) -> None:
    import json as _json

    from core import db
    from core.webui import WebUI

    statements: list[str] = []

    class Cursor:
        rowcount = 4

        async def execute(self, sql: str, params: Any = None) -> None:
            statements.append(sql)

        async def __aenter__(self) -> "Cursor":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    class Conn:
        def cursor(self) -> Cursor:
            return Cursor()

        async def commit(self) -> None:
            return None

        async def __aenter__(self) -> "Conn":
            return self

        async def __aexit__(self, *exc: Any) -> None:
            return None

    monkeypatch.setattr(db, "get_conn_ctx", lambda: Conn())
    response = await WebUI.clear_failed_agent_tasks(object())  # type: ignore[arg-type]
    assert _json.loads(response.body) == {"status": "cleared", "deleted": 4}
    assert statements == ["DELETE FROM agent_tasks WHERE status='failed'"]


@pytest.mark.asyncio
async def test_a_loop_pauses_instead_of_failing_when_the_engine_circuit_is_open(
    monkeypatch: Any,
) -> None:
    """Run 685 burnt 30 steps in milliseconds against an open circuit and ended failed."""
    from core.agent_core import _agent_loop_manager
    from core.external_endpoints import timeout_breaker

    breaker = timeout_breaker.get_breaker("dead-engine")
    breaker.record_timeout()
    breaker.record_timeout()
    assert breaker.is_open and breaker.retry_in() > 0

    calls: list[str] = []

    async def fake_call(
        prompt: Any, engine_name: Any, cortex_scope: str = "agent"
    ) -> str:
        calls.append(str(engine_name))
        return ""

    async def fake_persist(**kwargs: Any) -> int:
        fake_persist.seen = kwargs  # type: ignore[attr-defined]
        return 1

    monkeypatch.setattr(_agent_loop_manager, "_call_engine_direct", fake_call)
    monkeypatch.setattr(_agent_loop_manager, "_persist_agentic_turn", fake_persist)
    try:
        result = await _agent_loop_manager.run_agentic_turn(
            goal="read a long document",
            engine="dead-engine",
            max_iterations=30,
            timeout_seconds=30.0,
        )
    finally:
        timeout_breaker._breakers.pop("dead-engine", None)

    assert result["stop_reason"] == "paused_engine_unresponsive"
    assert calls == []  # the dead engine was not asked once
    assert any(
        o.get("role") == "error" and "engine_unresponsive" in str(o.get("content"))
        for o in result["observations"]
    )


def test_a_closed_circuit_or_no_engine_means_no_wait() -> None:
    from core.agent_core import _engine_circuit_wait
    from core.external_endpoints import timeout_breaker

    assert _engine_circuit_wait(None) is None
    assert _engine_circuit_wait("never-seen-engine") is None
    breaker = timeout_breaker.get_breaker("flaky")
    breaker.record_timeout()  # one timeout is below the threshold
    try:
        assert _engine_circuit_wait("flaky") is None
        breaker.record_timeout()
        assert _engine_circuit_wait("flaky") is not None
        breaker.record_success()
        assert _engine_circuit_wait("flaky") is None
    finally:
        timeout_breaker._breakers.pop("flaky", None)


@pytest.mark.asyncio
async def test_a_model_that_answers_in_text_twice_is_not_nudged_a_third_time(
    monkeypatch: Any,
) -> None:
    """Run 685 answered the same question over and over, then ran ``uname -a`` to look busy."""
    from core.agent_core import _agent_loop_manager

    replies = iter(
        ["The answer is 42.", "The answer is 42, as said.", "never asked for"]
    )
    calls: list[int] = []

    async def fake_call(
        prompt: Any, engine_name: Any, cortex_scope: str = "agent"
    ) -> str:
        calls.append(1)
        return next(replies)

    async def fake_persist(**kwargs: Any) -> int:
        return 1

    monkeypatch.setattr(_agent_loop_manager, "_call_engine_direct", fake_call)
    monkeypatch.setattr(_agent_loop_manager, "_persist_agentic_turn", fake_persist)
    result = await _agent_loop_manager.run_agentic_turn(
        goal="what is 6 times 7",
        engine="chatty-engine",
        max_iterations=30,
        timeout_seconds=30.0,
    )
    assert result["stop_reason"] == "model_done"
    assert len(calls) == 2  # asked, nudged once, accepted
    assert "42" in result["final_text"]


@pytest.mark.asyncio
async def test_a_resumed_task_does_not_carry_the_engine_errors_of_the_failed_attempt(
    monkeypatch: Any,
) -> None:
    from core.agent_core import _agent_loop_manager

    seen: list[Any] = []

    async def fake_call(
        prompt: Any, engine_name: Any, cortex_scope: str = "agent"
    ) -> str:
        seen.append(prompt)
        return "done and dusted"

    async def fake_persist(**kwargs: Any) -> int:
        fake_persist.observations = kwargs["result"]["observations"]  # type: ignore[attr-defined]
        return 1

    monkeypatch.setattr(_agent_loop_manager, "_call_engine_direct", fake_call)
    monkeypatch.setattr(_agent_loop_manager, "_persist_agentic_turn", fake_persist)
    prior = [
        {"iteration": 1, "role": "assistant", "content": "first answer"},
        {"iteration": 2, "role": "error", "content": "empty_model_response (timeout)"},
        {"iteration": 3, "role": "error", "content": "empty_model_response (timeout)"},
    ]
    await _agent_loop_manager.run_agentic_turn(
        goal="resume me",
        engine="chatty-engine",
        max_iterations=5,
        timeout_seconds=30.0,
        prior_observations=prior,
    )
    kept = fake_persist.observations  # type: ignore[attr-defined]
    assert not [o for o in kept if o.get("role") == "error"]
    assert any(o.get("content") == "first answer" for o in kept)


@pytest.mark.asyncio
async def test_the_persona_voiceover_builds_its_prompt_from_a_synthetic_message(
    monkeypatch: Any,
) -> None:
    """The real prompt builder rejected the bare message (no ``message_id``, then no ``date``)
    and the flat agent text went to the chat. The existing voiceover tests replaced the
    builder, so they never saw it."""
    import core.config as config
    from core.agent_core import AgentLoopManager

    async def engine(*args: Any, **kwargs: Any) -> str:
        return "fake-engine"

    seen: dict[str, Any] = {}

    async def reply(
        self: Any, prompt: Any, name: Any, scope: str = "agent", **kw: Any
    ) -> str:
        seen["prompt"] = prompt
        return "Ehi Jay, non riesco ad aprire quel file."

    monkeypatch.setattr(config, "get_active_cortex_engine", engine)
    monkeypatch.setattr(AgentLoopManager, "_call_engine_direct", reply)
    voiced = await AgentLoopManager().persona_voiceover(
        "I don't have access to your machine.",
        goal="Adesso?",
        context={"interface_path": "telegram/31321637"},
        message=None,
    )
    assert voiced == "Ehi Jay, non riesco ad aprire quel file."
    # What the engine gets is the prompt an ordinary chat reply gets: the persona in
    # ``instructions`` and the report to voice as the text, not an agent message pair.
    sent = seen["prompt"]
    assert sent.get("instructions")
    assert not sent.get("agent_mode")
    assert "I don't have access to your machine." in sent["input"]["payload"]["text"]
