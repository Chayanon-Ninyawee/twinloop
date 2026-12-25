"""Engine-agnostic task runner: logs every event that passes to the UI."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence

from twinloop.engines.base import Engine
from twinloop.events import LIVE_ONLY, Event
from twinloop.log import EventLog
from twinloop.pictures import Picture


async def run_task(engine: Engine, task: str, log: EventLog, *, send: str | None = None,
                   kind: str = "task", pictures: Sequence[Picture] = (), turn: str = "") -> AsyncIterator[Event]:
    """Run one task. `send` is what the engine gets when it differs from what
    you typed (session pins in front); the log keeps your task. kind
    "compact" runs engine.compact(task) instead; "checkpoint" is twinloop's
    own memory task. Both are logged under their kind, so transcripts skip
    them. pictures: go with the task; the log only says what they are.
    turn: the task's id in the log (transcript.Turn)."""
    log.write("task" if kind == "task" else kind,
              {"engine": engine.name, "requested_model": engine.model, "task": task, **({"turn": turn} if turn else {}),
               **({"pictures": [p.about() for p in pictures]} if pictures else {})})
    events: AsyncIterator[Event] | None = None
    try:
        events = engine.compact(task) if kind == "compact" else engine.run(
            send if send is not None else task, *([pictures] if pictures else []))
        async for ev in events:
            if ev.kind not in LIVE_ONLY:  # the full Text follows; keep logs small
                log.event(ev)
            yield ev
    finally:
        # Whoever listens can stop early: then the run ends now, not when it's collected.
        if (aclose := getattr(events, "aclose", None)) is not None:
            await aclose()
        # Lets a later `twinloop -c` find and replay this conversation.
        # (Memory cleanup, a goal's reviewer and tester, its draft and sub-agents have throwaway conversations.)
        if kind not in ("memory_lint", "goal_review", "goal_test", "goal_draft", "subagent"):
            log.write("turn_end", {"engine": engine.name, "conversation_id": engine.conversation_id})
