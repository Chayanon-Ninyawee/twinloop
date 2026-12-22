"""PermissionGate: the single choke point every engine must call before a tool
runs. Policy -> (maybe) human approval -> final allow/deny. Fails closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from twinloop.events import Answer, ApprovalNeeded, Event
from twinloop.log import EventLog
from twinloop.policy import Decision, Verdict, decide

Emit = Callable[[Event], Awaitable[None]]
Policy = Callable[[str, dict[str, Any], Path], Decision]


# Told to the agent when nobody answers, so it keeps going instead of stalling.
NO_ANSWER = ("no answer from the user within {seconds}s (they may be away), so this action was not run. "
             "Do not retry it now. Continue with the parts of the task that don't need it, and at the end "
             "list the actions that still need the user's approval.")


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    reason: str


class PermissionGate:
    def __init__(
        self,
        project_root: Path,
        log: EventLog | None = None,
        *,
        approval_timeout: float = 300.0,
        max_steps: int = 30,
        policy: Policy = decide,
        rules: Any = None,
    ):
        self.project_root = project_root.resolve()
        self.log = log
        self.approval_timeout = approval_timeout
        self.max_steps = max_steps
        self.policy = policy
        self.rules = rules
        # "Allow for this session" answers; kept across tasks, not across runs
        # of twinloop. Keys come from policy.Decision.remember.
        self.session_allowed: set[str] = set()
        self.start_run()

    def start_run(self) -> None:
        self.steps = 0
        self.limit_hit = False
        self._approved: set[str] = set()
        self._pending: dict[str, asyncio.Future[Answer]] = {}

    def was_approved(self, tool_id: str) -> bool:
        return tool_id in self._approved

    def deny_pending(self) -> None:
        """Answer every open approval with deny (used on Ctrl+C / shutdown)."""
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_result(Answer(False))

    async def check(self, tool_id: str, tool: str, tool_input: dict[str, Any], emit: Emit) -> GateResult:
        result = await self._check(tool_id, tool, tool_input, emit)
        if result.allowed:
            self._approved.add(tool_id)
        if self.log:
            self.log.write(
                "decision",
                {"id": tool_id, "tool": tool, "allowed": result.allowed, "reason": result.reason, "step": self.steps},
            )
        return result

    async def _check(self, tool_id: str, tool: str, tool_input: dict[str, Any], emit: Emit) -> GateResult:
        if tool_id in self._approved:
            return GateResult(True, "already approved")
        self.steps += 1
        if self.steps > self.max_steps:
            self.limit_hit = True
            return GateResult(False, f"step limit reached ({self.max_steps})")

        try:
            decision = (self.policy(tool, tool_input, self.project_root, self.rules)
                        if self.rules is not None else self.policy(tool, tool_input, self.project_root))
        except Exception as exc:  # policy bug -> deny
            return GateResult(False, f"policy error: {exc!r}")

        if decision.verdict is Verdict.ALLOW:
            return GateResult(True, decision.reason)
        if decision.verdict is Verdict.DENY:
            return GateResult(False, decision.reason)
        if decision.verdict is not Verdict.ASK:
            return GateResult(False, f"unexpected verdict {decision.verdict!r}")

        if decision.remember and decision.remember in self.session_allowed:
            return GateResult(True, f"allowed earlier this session ({decision.reason})")

        fut: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
        self._pending[tool_id] = fut
        try:
            await emit(ApprovalNeeded(tool_id, tool, dict(tool_input), decision.reason,
                                      can_remember=decision.remember is not None,
                                      timeout=self.approval_timeout, _future=fut))
            ans = await asyncio.wait_for(fut, self.approval_timeout)
        except TimeoutError:
            return GateResult(False, NO_ANSWER.format(seconds=round(self.approval_timeout)))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return GateResult(False, f"approval error: {exc!r}")
        finally:
            self._pending.pop(tool_id, None)
        if not isinstance(ans, Answer):
            return GateResult(False, f"approval error: bad answer {ans!r}")
        if ans.ok:
            if ans.remember and decision.remember:
                self.session_allowed.add(decision.remember)
                return GateResult(True, f"approved by user for this session ({decision.reason})")
            return GateResult(True, f"approved by user ({decision.reason})")
        if ans.reason:
            return GateResult(False, f"denied by user ({decision.reason}). The user says: {ans.reason}")
        return GateResult(False, f"denied by user ({decision.reason})")
