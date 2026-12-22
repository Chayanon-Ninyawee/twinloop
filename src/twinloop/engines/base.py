"""The swap point. Every engine (SDK today, own loop or local model later)
implements this protocol and nothing else is visible to the UI."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from twinloop.events import Event


@runtime_checkable
class Engine(Protocol):
    name: str

    def run(self, task: str) -> AsyncIterator[Event]:
        """Do one task, streaming events. Must end with exactly one Done
        (possibly preceded by Error). Must route every tool call through the
        shared PermissionGate before executing it."""
        ...

    async def cancel(self) -> None:
        """Stop the current run as soon as possible. run() then yields
        Done(reason="cancelled") and returns. Safe to call when idle."""
        ...
