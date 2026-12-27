"""Scripted engine for tests. Uses the real PermissionGate, so tests exercise
the same permission path a real engine does."""

from __future__ import annotations

import asyncio
import itertools
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from twinloop.engines._stream import stream
from twinloop.engines.base import ModelInfo
from twinloop.events import Done, Event, MessageRead, Text, TextDelta, ThinkingDelta, ToolRequest, ToolResult, Usage

FAKE_CONTEXT_WINDOW = 200_000
from twinloop.gate import PermissionGate
from twinloop.pictures import Picture


@dataclass
class Say:
    text: str


@dataclass
class Think:
    text: str


@dataclass
class UseTool:
    name: str
    input: dict[str, Any] = field(default_factory=dict)
    result: str = "ok"
    effect: Any = None  # called with the input when the gate allows it (tests: e.g. write the file)


@dataclass
class Wait:
    seconds: float


@dataclass
class Crash:
    message: str = "boom"


@dataclass
class Fail:
    """The run ends with an error of the service."""
    message: str = "overloaded"
    temporary: bool = True
    limit: bool = False              # the usage limit was hit
    resets_at: float | None = None   # and resets then


Step = Say | Think | UseTool | Wait | Crash | Fail


FAKE_MODELS = [
    ModelInfo("default", "Default", "fake default", resolved="fake-small"),
    ModelInfo("small", "Fake Small", "pretend small model", resolved="fake-small"),
    ModelInfo("large", "Fake Large", "pretend large model", resolved="fake-large"),
]


class FakeEngine:
    name = "fake"
    takes_pictures = True
    model: str | None = None
    gone: Any = frozenset()  # ids of conversations it "no longer has", as Claude Code deletes old ones

    def set_model(self, model: str | None) -> None:
        model = (model or "").strip()
        self.model = None if model in ("", "default") else model

    async def list_models(self) -> list[ModelInfo]:
        return list(FAKE_MODELS)

    def _resolved(self) -> str:
        for m in FAKE_MODELS:
            if (self.model or "default") in (m.id, m.resolved):
                return m.resolved or m.id
        return self.model or "fake-small"

    def __init__(self, gate: PermissionGate, script: list[Step]):
        self.gate = gate
        self.script = script
        self.executed: list[UseTool] = []  # tools that actually "ran" (with the input that ran)
        self.sandboxed: list[bool] = []
        self.history: list[str] = []  # tasks in the current conversation
        self.pictures: list[tuple[str, list[Picture]]] = []  # (task or message, its pictures), once "read"
        self.compactions: list[str] = []  # instructions of each compact()
        self.conversation_id: str | None = None
        self._cancel = asyncio.Event()
        self._inbox: list[tuple[str, str]] = []  # messages sent while running, not read yet
        self._inbox_pictures: dict[str, list[Picture]] = {}
        self._ids = itertools.count(1)

    async def reset(self) -> None:
        self.history = []
        self.conversation_id = None

    async def resume(self, conversation_id: str) -> None:
        self.history = [f"<resumed {conversation_id}>"]
        self.conversation_id = conversation_id

    async def close(self) -> None:
        pass

    def run(self, task: str, pictures: Sequence[Picture] = ()) -> AsyncIterator[Event]:
        if self.conversation_id in self.gone:  # it gets nothing of the task
            self.gate.start_run()
            lost = Done("error", f"No conversation found with session ID: {self.conversation_id}", lost=True)

            async def work(emit) -> None:
                await emit(lost)

            return stream(work)
        self.history.append(task)
        if pictures:
            self.pictures.append((task, list(pictures)))
        self._inbox_pictures = {}
        self.conversation_id = self.conversation_id or f"fake-{uuid.uuid4().hex[:8]}"
        self._cancel = asyncio.Event()
        self._inbox = []
        self.gate.start_run()
        return stream(self._work)

    def add_message(self, msg_id: str, text: str, pictures: Sequence[Picture] = ()) -> None:
        if pictures:
            self._inbox_pictures[msg_id] = list(pictures)
        self._inbox.append((msg_id, text))

    def compact(self, instructions: str = "") -> AsyncIterator[Event]:
        self.compactions.append(instructions)
        self.history = [f"<compacted: {len(self.history)} tasks>"]

        async def work(emit) -> None:
            await emit(Done("completed"))

        return stream(work)

    async def cancel(self) -> None:
        self._cancel.set()
        self.gate.deny_pending()

    async def _work(self, emit) -> None:
        out_tokens = 0
        for step in self.script:
            if self._cancel.is_set():
                await emit(Done("cancelled"))
                return
            match step:
                case Say(text):
                    for i in range(0, len(text), 12):  # stream it, like a real model
                        await emit(TextDelta(text[i:i + 12]))
                    await emit(Text(text))
                    # pretend token counts, so the UI's usage display can be seen
                    out_tokens += max(1, len(text) // 4)
                    await emit(Usage(input_tokens=1200 + 40 * len(self.history), output_tokens=out_tokens,
                                     context_tokens=1200 + 40 * len(self.history) + out_tokens,
                                     context_window=FAKE_CONTEXT_WINDOW))
                case Think(text):
                    for i in range(0, len(text), 12):
                        await emit(ThinkingDelta(text[i:i + 12]))
                case Wait(seconds):
                    try:
                        await asyncio.wait_for(self._cancel.wait(), seconds)
                    except TimeoutError:
                        pass
                case Crash(message):
                    raise RuntimeError(message)
                case Fail(message, temporary, limit, resets_at):
                    await emit(Done("error", message, temporary=temporary and not limit, limit=limit, resets_at=resets_at))
                    return
                case UseTool(name, inp, result):
                    tid = f"fake_{next(self._ids)}"
                    await emit(ToolRequest(tid, name, inp))
                    verdict = await self.gate.check(tid, name, inp, emit)
                    if self.gate.limit_hit:
                        await emit(ToolResult(tid, verdict.reason, is_error=True))
                        await emit(Done("step_limit", verdict.reason))
                        return
                    if verdict.allowed and not self._cancel.is_set():
                        run = self.gate.runnable_input(name, inp, verdict, tid)
                        self.executed.append(step if run is inp else UseTool(name, run, result))
                        self.sandboxed.append(verdict.sandbox)
                        failed = False
                        if self.gate.box is not None and name not in ("WebFetch", "WebSearch"):
                            ans = await self.gate.use(name, inp, emit)
                            result, failed = ans.text, ans.error
                        elif getattr(step, "effect", None) is not None:
                            step.effect(run)
                        self.gate.finished(tid)
                        await emit(ToolResult(tid, result, is_error=failed))
                    else:
                        await emit(ToolResult(tid, f"denied: {verdict.reason}", is_error=True))
                    if not self._cancel.is_set():  # a real model reads them with the tool results
                        inbox, self._inbox = self._inbox, []
                        for mid, text in inbox:
                            self.history.append(text)
                            if mid in self._inbox_pictures:
                                self.pictures.append((text, self._inbox_pictures.pop(mid)))
                            await emit(MessageRead(mid, text))
        await emit(Done("cancelled" if self._cancel.is_set() else "completed", model=self._resolved()))
