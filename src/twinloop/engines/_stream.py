"""Helper for engines: run a worker coroutine that emit()s events, and expose
them as an async iterator that always ends with exactly one Done."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable

from twinloop.events import Done, Error, Event

Worker = Callable[[Callable[[Event], Awaitable[None]]], Awaitable[None]]


async def stream(worker: Worker) -> AsyncIterator[Event]:
    q: asyncio.Queue[Event] = asyncio.Queue()

    async def emit(ev: Event) -> None:
        await q.put(ev)

    task = asyncio.create_task(worker(emit))
    try:
        while True:
            getter = asyncio.ensure_future(q.get())
            await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if getter.done():
                ev = getter.result()
                yield ev
                if isinstance(ev, Done):
                    return
                continue
            getter.cancel()
            # Worker finished: flush what it left, then make sure we end with Done.
            while not q.empty():
                ev = q.get_nowait()
                yield ev
                if isinstance(ev, Done):
                    return
            exc = None if task.cancelled() else task.exception()
            if exc is not None:
                yield Error(f"engine crashed: {exc!r}")
                yield Done("error", repr(exc))
            elif task.cancelled():
                yield Done("cancelled")
            else:
                yield Done("error", "engine ended without Done")
            return
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
