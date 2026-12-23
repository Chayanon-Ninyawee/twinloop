"""PermissionGate: the single choke point every engine must call before a tool
runs. Policy -> (maybe) human approval -> final allow/deny. Fails closed.
"""

from __future__ import annotations

import asyncio
import time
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
    sandbox: bool = False  # run it with gate.runnable_input(), never as-is


def _sandbox_available() -> bool:
    from twinloop import sandbox

    return sandbox.available()


# Shown to the agent (not the user) when a long command is sent back.
SPLIT_MESSAGE = (
    "Not run, and the user was not asked: this command needs approval and {why}, which is too long to "
    "review at a glance. Run it again as separate short commands, one step per call, each on one line. "
    "Read-only steps then run without approval. Don't move the same "
    "logic into a script file to run it in one go."
)

# For every engine's system prompt: fewer, shorter approvals.
AGENT_GUIDANCE = (
    "You are running inside twinloop, a harness where a human approves edits, shell commands and "
    "network calls that aren't known to be safe. Keep shell commands short and simple: one step per "
    "call, one line, no long chains with && or ;, no heredocs or multi-line scripts. Read-only commands "
    "(ls, cat, grep, rg, find, git status/diff/log, ...) run without approval, so prefer them, and "
    "use separate calls instead of combining them with commands that change things. Don't nest commands "
    "($(...), backticks, sh -c, xargs, find -exec): run the inner command first and use its output in "
    "the next call. Long or nested commands that need approval are sent back to you to split. "
    "Commands that need nothing outside the project run in a sandbox without approval: no network, "
    "an empty home folder, and changes to .git are not kept. If a command needs more than that "
    "(network, git commit, files outside the project), start it with TWINLOOP_OUTSIDE=1 and the user "
    "will be asked."
)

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
        sandbox_available: Callable[[], bool] | None = None,
    ):
        self.project_root = project_root.resolve()
        self.log = log
        self.approval_timeout = approval_timeout
        self.max_steps = max_steps
        self.policy = policy
        self.rules = rules
        self.sandbox_available = sandbox_available or _sandbox_available
        # "Allow for this session" answers; kept across tasks, not across runs
        # of twinloop. Keys come from policy.Decision.remember.
        self.session_allowed: set[str] = set()
        self.started_ns = time.time_ns()  # sandboxed changes after this are "this session"
        # Extra system-prompt sections (memory), read when an engine opens a
        # conversation; every engine puts system_prompt() into its prompt.
        self.prompt_sections: list[Any] = []
        self.start_run()

    def start_run(self) -> None:
        self.steps = 0
        self.limit_hit = False
        self._approved: set[str] = set()
        self._sandboxed: set[str] = set()
        self._runnable: dict[str, dict[str, Any]] = {}
        self._pending: dict[str, asyncio.Future[Answer]] = {}

    def _sandbox_mode(self) -> str:
        return getattr(self.rules, "sandbox", "off") if self.rules is not None else "off"

    def _long_commands(self) -> str:
        return getattr(self.rules, "long_commands", "split") if self.rules is not None else "split"

    def _why_no_sandbox(self) -> str | None:
        """None if commands can be sandboxed here, else the reason."""
        from twinloop import sandbox

        try:
            if not self.sandbox_available():
                return "the sandbox (bubblewrap) can't run here"
            return sandbox.unusable_reason(self.project_root)
        except Exception as exc:
            return f"the sandbox check failed ({exc!r})"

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
            if result.sandbox:
                self._sandboxed.add(tool_id)
        if self.log:
            self.log.write(
                "decision",
                {"id": tool_id, "tool": tool, "allowed": result.allowed, "reason": result.reason,
                 "sandbox": result.sandbox, "step": self.steps},
            )
        return result

    def system_prompt(self) -> str:
        """AGENT_GUIDANCE plus the extra sections. A section that fails is
        left out (it's only context)."""
        parts = [AGENT_GUIDANCE]
        for section in self.prompt_sections:
            try:
                text = section()
            except Exception:
                continue
            if text:
                parts.append(text)
        return "\n\n".join(parts)

    def runnable_input(self, tool: str, tool_input: dict[str, Any], result: GateResult,
                       tool_id: str | None = None) -> dict[str, Any]:
        """The input to actually run. For a sandboxed Bash call, the command is
        wrapped in bubblewrap. Engines must run THIS, not the original.

        With tool_id, the first answer is remembered and returned again for
        that id (so a second permission check never re-wraps or swaps in a
        different input)."""
        if tool_id is not None and tool_id in self._runnable:
            return self._runnable[tool_id]
        if not result.sandbox:
            run = tool_input
        else:
            cmd = tool_input.get("command") if tool == "Bash" else None
            if not isinstance(cmd, str):
                raise ValueError(f"cannot sandbox {tool}")  # callers treat errors as deny
            from twinloop import sandbox

            from twinloop.policy import SANDBOX_FIRST

            run = {**tool_input, "command": sandbox.wrap(cmd, self.project_root,
                                                         hint=SANDBOX_FIRST in (result.reason or ""),
                                                         session=self.started_ns)}
        if tool_id is not None:
            self._runnable[tool_id] = run
        return run

    async def _check(self, tool_id: str, tool: str, tool_input: dict[str, Any], emit: Emit) -> GateResult:
        if tool_id in self._approved:
            return GateResult(True, "already approved", sandbox=tool_id in self._sandboxed)
        self.steps += 1
        if self.steps > self.max_steps:
            self.limit_hit = True
            return GateResult(False, f"step limit reached ({self.max_steps})")

        try:
            decision = (self.policy(tool, tool_input, self.project_root, self.rules)
                        if self.rules is not None else self.policy(tool, tool_input, self.project_root))
        except Exception as exc:  # policy bug -> deny
            return GateResult(False, f"policy error: {exc!r}")

        box = bool(getattr(decision, "sandbox", False))
        why_not = self._why_no_sandbox() if box else None
        if why_not:
            if decision.verdict is Verdict.ALLOW:
                decision = Decision(Verdict.ASK, f"{decision.reason}, but {why_not}",
                                    getattr(decision, "remember", None))
            box = False
            if self._sandbox_mode() == "all":
                return GateResult(False, f"sandbox = \"all\" but {why_not}, so nothing runs")

        if decision.verdict is Verdict.ALLOW:
            return GateResult(True, decision.reason + (" · sandboxed" if box else ""), sandbox=box)
        if decision.verdict is Verdict.DENY:
            return GateResult(False, decision.reason)
        if decision.verdict is not Verdict.ASK:
            return GateResult(False, f"unexpected verdict {decision.verdict!r}")

        if decision.remember and decision.remember in self.session_allowed:
            return GateResult(True, f"allowed earlier this session ({decision.reason})", sandbox=box)

        if tool == "Bash" and self._long_commands() == "split":
            from twinloop.risk import too_long

            why_long = too_long(str(tool_input.get("command", "")))
            if why_long:
                return GateResult(False, SPLIT_MESSAGE.format(why=why_long))
        try:
            from twinloop.risk import assess

            from twinloop.undo import changed_since

            recent = changed_since(self.project_root, self.started_ns) if tool == "Bash" else None
            risk = assess(tool, tool_input, self.project_root, recent=recent)
        except Exception as exc:  # never let the analysis hide an action: treat as high
            from twinloop.risk import Assessment

            risk = Assessment()
            risk.add("high", f"twinloop couldn't analyse this ({exc!r}): read it carefully")
        can_sandbox = (tool == "Bash" and not box and isinstance(tool_input.get("command"), str)
                       and self._why_no_sandbox() is None)
        fut: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
        self._pending[tool_id] = fut
        try:
            await emit(ApprovalNeeded(tool_id, tool, dict(tool_input), decision.reason,
                                      # high risk: decide every time, never "for the session"
                                      can_remember=decision.remember is not None and risk.level != "high",
                                      timeout=self.approval_timeout, risk=risk.level, notes=risk.ranked(),
                                      long=risk.long, can_sandbox=can_sandbox, sandboxed=box, _future=fut))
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
            if ans.sandbox and can_sandbox:
                return GateResult(True, f"approved by user, sandboxed ({decision.reason})", sandbox=True)
            if ans.remember and decision.remember and risk.level != "high":
                self.session_allowed.add(decision.remember)
                return GateResult(True, f"approved by user for this session ({decision.reason})", sandbox=box)
            return GateResult(True, f"approved by user ({decision.reason})", sandbox=box)
        if ans.reason:
            return GateResult(False, f"denied by user ({decision.reason}). The user says: {ans.reason}")
        return GateResult(False, f"denied by user ({decision.reason})")
