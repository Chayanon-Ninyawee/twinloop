"""Engine-neutral events. The UI and the logger only ever see these."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal


@dataclass(frozen=True)
class Text:
    kind: ClassVar[str] = "text"
    text: str


@dataclass(frozen=True)
class ToolRequest:
    kind: ClassVar[str] = "tool_request"
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    kind: ClassVar[str] = "tool_result"
    id: str
    output: str
    is_error: bool = False


@dataclass(eq=False)
class ApprovalNeeded:
    """The gate is waiting for a human decision.

    The UI answers with ``approve()`` or ``deny()``. If nobody answers before
    the gate's timeout, the gate denies.
    """

    kind: ClassVar[str] = "approval_needed"
    id: str
    tool: str
    input: dict[str, Any]
    reason: str
    _future: asyncio.Future[bool] | None = field(default=None, repr=False)

    def approve(self) -> None:
        self._answer(True)

    def deny(self) -> None:
        self._answer(False)

    def _answer(self, ok: bool) -> None:
        if self._future is not None and not self._future.done():
            self._future.set_result(ok)


DoneReason = Literal["completed", "cancelled", "step_limit", "max_turns", "error"]


@dataclass(frozen=True)
class Done:
    kind: ClassVar[str] = "done"
    reason: DoneReason = "completed"
    detail: str = ""
    model: str | None = None  # concrete model that actually ran, if the engine knows


@dataclass(frozen=True)
class Error:
    kind: ClassVar[str] = "error"
    message: str


Event = Text | ToolRequest | ToolResult | ApprovalNeeded | Done | Error


def event_to_dict(ev: Event) -> dict[str, Any]:
    """JSON-safe view of an event (private fields dropped)."""
    data = {k: v for k, v in vars(ev).items() if not k.startswith("_")}
    return {"kind": ev.kind, **data}
