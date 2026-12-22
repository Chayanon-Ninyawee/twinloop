"""Terminal chat UI. Knows only Engine + Events; never which engine runs.

Ctrl+C: during a run -> cancel it (pending approval = deny), back to prompt.
        twice during a run -> hard exit. At the prompt -> exit.
"""

from __future__ import annotations

import asyncio
import os
from typing import TextIO

from twinloop.engines.base import Engine, ModelInfo, describe_model
from twinloop.events import ApprovalNeeded, Done, Error, Event, Text, ToolRequest, ToolResult
from twinloop.inputs import COMMANDS, INTERRUPT, Kind, LineInput
from twinloop.log import EventLog
from twinloop.render import Renderer
from twinloop.session import run_task
from twinloop.transcript import Turn


class Repl:
    def __init__(self, engine: Engine, log: EventLog, input: LineInput, out: TextIO | None = None):
        self.engine = engine
        self.log = log
        self.input = input
        self.r = Renderer(out)
        self.running = False
        self.exit_requested = False
        self._sigints = 0
        self._interrupt = asyncio.Event()
        self._models: list[ModelInfo] | None = None
        self.turns: list[Turn] = []  # the current conversation (since /new)

    # -- input -------------------------------------------------------------------

    async def read_line(self, prompt: str, kind: Kind, abort: asyncio.Future | None = None) -> str | None:
        """A line, or None on EOF / Ctrl+C / abort (e.g. approval already timed out)."""
        task = asyncio.ensure_future(self.input.read(prompt, kind))
        waiter = asyncio.ensure_future(self._interrupt.wait())
        waits = {task, waiter} | ({abort} if abort is not None else set())
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if not task.done():
            task.cancel()
            return None
        result = task.result()
        if result is INTERRUPT:
            self.on_sigint()
            return None
        return result  # type: ignore[return-value]

    # -- signals -------------------------------------------------------------------

    def on_sigint(self) -> None:
        self._sigints += 1
        if not self.running:
            self.exit_requested = True
            self._interrupt.set()
            return
        if self._sigints >= 2:
            self.r.line("^C again: hard exit", "bold red")
            self.log.write("exit", {"reason": "double ctrl+c"})
            self.log.close()
            os._exit(130)
        self.r.warn("^C: cancelling (press again to force quit)")
        self._interrupt.set()
        asyncio.get_running_loop().create_task(self.engine.cancel())

    # -- events ----------------------------------------------------------------------

    async def handle(self, ev: Event) -> None:
        match ev:
            case Text(text):
                self.r.text(text)
            case ToolRequest():
                self.r.tool_request(ev)
            case ToolResult():
                self.r.tool_result(ev)
            case ApprovalNeeded():
                await self.ask(ev)
            case Error():
                self.r.error(ev)
            case Done():
                self.r.done(ev)

    @property
    def context_tasks(self) -> int:
        return len(self.turns)

    async def ask(self, ev: ApprovalNeeded) -> None:
        self.r.approval(ev)
        ans = await self.read_line("allow? [y/N] ", "approval", abort=ev._future)
        if ans is not None and ans.strip().lower() in ("y", "yes"):
            ev.approve()
            self._record_approval(ev.id, True)
            self.r.line("  approved", "green")
        else:
            ev.deny()
            self._record_approval(ev.id, False)
            self.r.line("  denied" + (" (no answer)" if ans is None else ""), "red")

    def show_transcript(self, turns: list[Turn], conversation_id: str) -> None:
        """Adopt an earlier conversation we are continuing; it is printed after
        the startup banner (or right away via flush_transcript())."""
        self.turns = list(turns)
        self._pending_transcript = conversation_id

    def flush_transcript(self) -> None:
        cid, self._pending_transcript = getattr(self, "_pending_transcript", None), None
        if cid:
            self.r.transcript(self.turns, cid)

    def _record_approval(self, approval_id: str, ok: bool) -> None:
        if self.turns:
            self.turns[-1].approvals[approval_id] = ok

    def cmd_history(self, arg: str) -> None:
        if not self.turns:
            self.r.dim("no tasks in this conversation yet")
            return
        if not arg:
            self.r.history_list(self.turns)
            return
        try:
            n = int(arg.lstrip("#"))
            turn = self.turns[n - 1]
            if n < 1:
                raise IndexError
        except (ValueError, IndexError):
            self.r.warn(f"no task {arg}; there are {len(self.turns)} (try /history)")
            return
        self.r.history_turn(n, turn.task, turn.events, turn.approvals)

    # -- models ------------------------------------------------------------------------

    async def models(self, timeout: float = 30) -> list[ModelInfo] | None:
        """Engine's model list (cached), or None if it can't tell (or Ctrl+C)."""
        if self._models is not None:
            return self._models
        task = asyncio.ensure_future(self.engine.list_models())
        waiter = asyncio.ensure_future(self._interrupt.wait())
        try:
            await asyncio.wait({task, waiter}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if not task.done():
            task.cancel()
            return None
        if task.cancelled() or task.exception() is not None:
            return None
        self._models = task.result()
        return self._models

    def model_names(self) -> list[str]:
        names = [m.id for m in self._models or []]
        return names + [m.resolved for m in self._models or [] if m.resolved and m.resolved not in names]

    def model_label(self) -> str:
        if self._models is None:
            return f"{self.engine.model or 'default'} (could not list models)"
        return describe_model(self.engine.model, self._models)

    def toolbar(self) -> str:
        ctx = f"context: {self.context_tasks} task{'s' if self.context_tasks != 1 else ''}"
        return f"{self.engine.name} · model: {self.model_label()} · {ctx} · /new · Alt+Enter newline"

    async def cmd_model(self, arg: str) -> None:
        models = await self.models()
        if not arg:
            self.r.models(self.model_label(), self.engine.model, models)
            return
        known = models is not None and arg in self.model_names()
        if models is not None and not known and arg != "default":
            self.r.warn(f"'{arg}' is not in this engine's list; trying it anyway")
        self.engine.set_model(arg)
        self.log.write("model", {"model": self.engine.model})
        self.r.line(f"model: {self.model_label()}", "bold")

    async def command(self, line: str) -> bool:
        """Handle a /command. Returns False to exit."""
        cmd, _, arg = line.partition(" ")
        if cmd in ("/exit", "/quit"):
            return False
        if cmd == "/model":
            await self.cmd_model(arg.strip())
        elif cmd == "/history":
            self.cmd_history(arg.strip())
        elif cmd == "/new":
            await self.engine.reset()
            self.turns = []
            self.log.write("reset", {})
            self.r.line("new conversation: previous context cleared", "bold")
        elif cmd == "/help":
            for name, meta in COMMANDS.items():
                self.r.line(f"  {name:<10} {meta}")
            self.r.dim("  /model <name> switches ('default' resets) · Ctrl+C cancels a task · Ctrl+D exits")
        else:
            self.r.warn(f"unknown command {cmd}; try /help")
        return True

    # -- loop ----------------------------------------------------------------------------

    async def run_one(self, task: str) -> Done | None:
        self.running = True
        self._sigints = 0
        self._interrupt.clear()
        last: Done | None = None
        turn = Turn(task)
        self.turns.append(turn)
        try:
            async for ev in run_task(self.engine, task, self.log):
                turn.events.append(ev)
                await self.handle(ev)
                if isinstance(ev, Done):
                    last = ev
        finally:
            self.running = False
            self._interrupt.clear()
        return last

    async def loop(self) -> None:
        await self.models()
        self.r.line(f"twinloop · engine: {self.engine.name} · model: {self.model_label()}", "bold")
        self.r.dim(f"log: {self.log.path} · /help · Ctrl+C cancels, Ctrl+C at prompt or Ctrl+D exits")
        self.flush_transcript()
        while not self.exit_requested:
            self.r.line()
            line = await self.read_line("❯ ", "task")
            if line is None:
                break
            task = line.strip()
            if not task:
                continue
            if task.startswith("/"):
                if not await self.command(task):
                    break
                continue
            await self.run_one(task)
        self.r.dim("bye")
