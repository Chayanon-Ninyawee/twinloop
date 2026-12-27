"""The swap point. Every engine (SDK today, own loop or local model later)
implements this protocol and nothing else is visible to the UI."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from twinloop.events import Event
from twinloop.pictures import Picture


@dataclass(frozen=True)
class ModelInfo:
    """A model an engine can use. `id` is what set_model() accepts (may be an
    alias such as "sonnet"); `resolved` is the concrete model it maps to."""

    id: str
    name: str = ""
    description: str = ""
    resolved: str | None = None


@runtime_checkable
class Engine(Protocol):
    name: str
    model: str | None  # requested model id/alias; None = engine default
    conversation_id: str | None  # id of the current conversation, once known
    takes_pictures: bool  # False: the UI refuses `:image`, and pictures are never passed

    def run(self, task: str, pictures: Sequence[Picture] = ()) -> AsyncIterator[Event]:
        """Do one task, streaming events. Must end with exactly one Done
        (possibly preceded by Error). Must route every tool call through the
        shared PermissionGate before executing it. pictures: the user's, for
        the model to see with the task; the conversation keeps them."""
        ...

    def add_message(self, msg_id: str, text: str, pictures: Sequence[Picture] = ()) -> None:
        """A message the user sent while run() is going. Give it to the model
        at the next point where that interrupts nothing (normally with the
        next tool results), and emit MessageRead(msg_id, text) once the model
        has it. If that never happens before Done, forget it: the UI still
        has it and decides what to do. `msg_id` is a new UUID each time.
        Ignored when nothing runs. Must not raise or block."""
        ...

    def compact(self, instructions: str = "") -> AsyncIterator[Event]:
        """Shrink the current conversation's context (the engine's own
        summarizing), keeping what `instructions` asks for. Streams events
        and ends with exactly one Done, like run(). The conversation goes on
        afterwards. Must not run tools."""
        ...

    async def cancel(self) -> None:
        """Stop the current run as soon as possible. run() then yields
        Done(reason="cancelled") and returns. Safe to call when idle."""
        ...

    async def reset(self) -> None:
        """Forget the conversation. Tasks continue the previous conversation
        until reset() is called; the next task after it starts fresh."""
        ...

    async def resume(self, conversation_id: str) -> None:
        """Continue an earlier conversation (e.g. from a previous twinloop run).
        The next task carries its context. If the engine doesn't have it any
        more, that task ends with Done("error", lost=True) and nothing of it
        was taken: twinloop then goes on in a new conversation (reset()) and
        sends the task again with the record from its own logs."""
        ...

    async def close(self) -> None:
        """Release resources (subprocesses, connections). Idempotent."""
        ...

    def set_model(self, model: str | None) -> None:
        """Use this model from the next task on. None = engine default."""
        ...

    async def list_models(self) -> list[ModelInfo]:
        """Models this engine can use, if it can tell. Must not spend model
        usage (no prompts). The default model's entry has id "default" when
        the engine has a notion of one."""
        ...


def describe_model(model: str | None, models: list[ModelInfo]) -> str:
    """Human label for the requested model, e.g. 'default → claude-opus-5-6'."""
    want = model or "default"
    for m in models:
        if want in (m.id, m.resolved):
            return f"{want} → {m.resolved}" if m.resolved and m.resolved != want else want
    return want if model else "engine default"
