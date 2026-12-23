"""Engine-agnostic task runner: logs every event that passes to the UI."""

from __future__ import annotations

from collections.abc import AsyncIterator

from twinloop.engines.base import Engine
from twinloop.events import Event
from twinloop.log import EventLog


async def run_task(engine: Engine, task: str, log: EventLog) -> AsyncIterator[Event]:
    log.write("task", {"engine": engine.name, "requested_model": engine.model, "task": task})
    try:
        async for ev in engine.run(task):
            if ev.kind != "text_delta":  # the full Text follows; keep logs small
                log.event(ev)
            yield ev
    finally:
        # Lets a later `twinloop -c` find and replay this conversation.
        log.write("turn_end", {"engine": engine.name, "conversation_id": engine.conversation_id})
