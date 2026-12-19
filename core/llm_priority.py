"""Who goes first when two pieces of work want the model.

One LLM chain runs at a time (``core.plugin_instance``): the Recon, the prompt and the actions of
a turn hold a lease, and every iteration of the Agent Lane and of a Drone takes the same lease.
With a plain lock the waiters are served in the order they arrived, so an agent loop that reads a
long document, one part per iteration, stands in line with a person's message at every turn and
makes it wait for a whole model call (on the web engine 35 to 115 seconds).

The lease here serves **people first**: a waiter that works for someone's message goes before a
waiter that works on an errand of the synth's own (``background``). Background work still runs: a
background waiter that has waited ``max_background_wait`` seconds is served next, so a busy chat
slows a long job down but never stops it. ``0`` turns that off (strict priority).

Work is marked as background by what it *is* (an agent loop, a drone), through a context variable
the decorator :func:`background_llm` sets for the whole call; nothing here reads a message.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

_background: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "llm_background", default=False
)

_T = TypeVar("_T")


def is_background() -> bool:
    """Whether the code running now is work the synth does on its own errand."""
    return _background.get()


def background_llm(
    function: Callable[..., Awaitable[_T]],
) -> Callable[..., Awaitable[_T]]:
    """Mark an async function (and what it awaits) as background work for the lease."""

    @functools.wraps(function)
    async def wrapper(*args: Any, **kwargs: Any) -> _T:
        token = _background.set(True)
        try:
            return await function(*args, **kwargs)
        finally:
            _background.reset(token)

    return wrapper


class PriorityLease:
    """One holder at a time; people's work before background work, background not starved."""

    def __init__(
        self,
        max_background_wait: Callable[[], float] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._locked = False
        self._foreground: deque[asyncio.Future[None]] = deque()
        self._background: deque[tuple[asyncio.Future[None], float]] = deque()
        self._max_wait = max_background_wait or (lambda: 600.0)
        self._clock = clock

    def locked(self) -> bool:
        return self._locked

    def waiting(self) -> tuple[int, int]:
        """``(foreground, background)`` waiters, for logs and tests."""
        return len(self._foreground), len(self._background)

    async def acquire(self, *, background: bool = False) -> None:
        if not self._locked and not self._foreground and not self._background:
            self._locked = True
            return
        future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        if background:
            self._background.append((future, self._clock()))
        else:
            self._foreground.append(future)
        try:
            await future
        except asyncio.CancelledError:
            if future.done() and not future.cancelled():
                # the lease had already been handed to this waiter: pass it on
                self._hand_over()
            raise

    def release(self) -> None:
        if not self._locked:
            raise RuntimeError("the lease is not held")
        self._hand_over()

    def _pop_live(
        self, queue: deque[Any], *, paired: bool
    ) -> asyncio.Future[None] | None:
        while queue:
            item = queue.popleft()
            future = item[0] if paired else item
            if not future.done():
                return future
        return None

    def _hand_over(self) -> None:
        """Give the lease to the next waiter, or free it."""
        chosen: asyncio.Future[None] | None = None
        limit = self._max_wait()
        if limit > 0 and self._background:
            oldest = self._background[0]
            if not oldest[0].done() and self._clock() - oldest[1] >= limit:
                chosen = self._pop_live(self._background, paired=True)
        if chosen is None:
            chosen = self._pop_live(self._foreground, paired=False)
        if chosen is None:
            chosen = self._pop_live(self._background, paired=True)
        if chosen is None:
            self._locked = False
            return
        chosen.set_result(None)  # ownership moves to the waiter; the lease stays locked
