"""People's turns go to the model before background work, and background work is not starved."""

from __future__ import annotations

import asyncio

import pytest

from core.llm_priority import PriorityLease, background_llm, is_background


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def take(
    lease: PriorityLease, name: str, order: list[str], *, background: bool
) -> None:
    await lease.acquire(background=background)
    order.append(name)


@pytest.mark.asyncio
async def test_people_go_before_background_and_each_keeps_its_order() -> None:
    lease = PriorityLease()
    order: list[str] = []
    await lease.acquire()  # someone holds it
    tasks = [
        asyncio.create_task(take(lease, "bg1", order, background=True)),
        asyncio.create_task(take(lease, "chat1", order, background=False)),
        asyncio.create_task(take(lease, "bg2", order, background=True)),
        asyncio.create_task(take(lease, "chat2", order, background=False)),
    ]
    await settle()
    assert lease.waiting() == (2, 2)
    for _ in range(4):
        lease.release()
        await settle()
    assert order == ["chat1", "chat2", "bg1", "bg2"]
    lease.release()
    assert not lease.locked()
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_a_background_step_that_waited_too_long_goes_next() -> None:
    now = [0.0]
    lease = PriorityLease(max_background_wait=lambda: 100.0, clock=lambda: now[0])
    order: list[str] = []
    await lease.acquire()
    bg = asyncio.create_task(take(lease, "bg", order, background=True))
    await settle()
    now[0] = 150.0  # waited longer than the limit
    chat = asyncio.create_task(take(lease, "chat", order, background=False))
    await settle()
    lease.release()
    await settle()
    assert order == ["bg"]  # served before the chat that came later
    lease.release()
    await settle()
    assert order == ["bg", "chat"]
    lease.release()
    await asyncio.gather(bg, chat)


@pytest.mark.asyncio
async def test_with_the_limit_off_a_background_step_waits_for_every_chat() -> None:
    now = [0.0]
    lease = PriorityLease(max_background_wait=lambda: 0.0, clock=lambda: now[0])
    order: list[str] = []
    await lease.acquire()
    bg = asyncio.create_task(take(lease, "bg", order, background=True))
    await settle()
    now[0] = 10_000.0
    chat = asyncio.create_task(take(lease, "chat", order, background=False))
    await settle()
    lease.release()
    await settle()
    assert order == ["chat"]
    lease.release()
    await settle()
    lease.release()
    await asyncio.gather(bg, chat)


@pytest.mark.asyncio
async def test_a_waiter_that_gives_up_leaves_nothing_behind() -> None:
    lease = PriorityLease()
    await lease.acquire()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(lease.acquire(background=True), timeout=0.01)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(lease.acquire(), timeout=0.01)
    lease.release()
    assert not lease.locked()  # nobody was left waiting
    await asyncio.wait_for(lease.acquire(), timeout=1)  # and it can be taken again
    lease.release()


@pytest.mark.asyncio
async def test_a_waiter_cancelled_after_it_was_chosen_passes_the_lease_on() -> None:
    lease = PriorityLease()
    order: list[str] = []
    await lease.acquire()
    first = asyncio.create_task(take(lease, "first", order, background=False))
    second = asyncio.create_task(take(lease, "second", order, background=False))
    await settle()
    lease.release()  # chosen: first
    first.cancel()  # cancelled before it ran
    await settle()
    assert order == ["second"]
    lease.release()
    assert not lease.locked()
    await asyncio.gather(second, return_exceptions=True)


@pytest.mark.asyncio
async def test_the_decorator_marks_the_whole_call_and_only_it() -> None:
    seen: list[bool] = []

    @background_llm
    async def errand() -> str:
        seen.append(is_background())
        await asyncio.sleep(0)
        seen.append(is_background())
        return "done"

    assert not is_background()
    assert await errand() == "done"
    assert seen == [True, True] and not is_background()


@pytest.mark.asyncio
async def test_the_real_chain_lease_serves_a_message_before_an_agent_step() -> None:
    from core import plugin_instance

    order: list[str] = []

    async def chain(name: str) -> None:
        async with plugin_instance._llm_chain_lease():
            order.append(name)
            await asyncio.sleep(0.01)

    @background_llm
    async def agent_step(name: str) -> None:
        await chain(name)

    holding, let_go = asyncio.Event(), asyncio.Event()

    async def holder() -> None:
        # in its own task: what runs after it must not inherit "already inside a chain"
        async with plugin_instance._llm_chain_lease():
            holding.set()
            await let_go.wait()

    held = asyncio.create_task(holder())
    await holding.wait()
    step = asyncio.create_task(agent_step("agent"))
    await settle()
    message = asyncio.create_task(chain("message"))
    await settle()
    let_go.set()
    await held
    await asyncio.gather(step, message)
    assert order == ["message", "agent"]
