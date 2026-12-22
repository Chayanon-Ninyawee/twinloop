"""Scripted engine for tests. Uses the real PermissionGate, so tests exercise
the same permission path a real engine does."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from twinloop.engines._stream import stream
from twinloop.events import Done, Event, Text, ToolRequest, ToolResult
from twinloop.gate import PermissionGate


@dataclass
class Say:
    text: str


@dataclass
class UseTool:
    name: str
    input: dict[str, Any] = field(default_factory=dict)
    result: str = "ok"


@dataclass
class Wait:
    seconds: float


@dataclass
class Crash:
    message: str = "boom"


Step = Say | UseTool | Wait | Crash


class FakeEngine:
    name = "fake"

    def __init__(self, gate: PermissionGate, script: list[Step]):
        self.gate = gate
        self.script = script
        self.executed: list[UseTool] = []  # tools that actually "ran"
        self._cancel = asyncio.Event()
        self._ids = itertools.count(1)

    def run(self, task: str) -> AsyncIterator[Event]:
        self._cancel = asyncio.Event()
        self.gate.start_run()
        return stream(self._work)

    async def cancel(self) -> None:
        self._cancel.set()
        self.gate.deny_pending()

    async def _work(self, emit) -> None:
        for step in self.script:
            if self._cancel.is_set():
                await emit(Done("cancelled"))
                return
            match step:
                case Say(text):
                    await emit(Text(text))
                case Wait(seconds):
                    try:
                        await asyncio.wait_for(self._cancel.wait(), seconds)
                    except TimeoutError:
                        pass
                case Crash(message):
                    raise RuntimeError(message)
                case UseTool(name, inp, result):
                    tid = f"fake_{next(self._ids)}"
                    await emit(ToolRequest(tid, name, inp))
                    verdict = await self.gate.check(tid, name, inp, emit)
                    if self.gate.limit_hit:
                        await emit(ToolResult(tid, verdict.reason, is_error=True))
                        await emit(Done("step_limit", verdict.reason))
                        return
                    if verdict.allowed and not self._cancel.is_set():
                        self.executed.append(step)
                        await emit(ToolResult(tid, result))
                    else:
                        await emit(ToolResult(tid, f"denied: {verdict.reason}", is_error=True))
        await emit(Done("cancelled" if self._cancel.is_set() else "completed"))
