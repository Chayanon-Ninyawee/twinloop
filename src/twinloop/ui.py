"""Terminal chat UI. Knows only Engine + Events; never which engine runs.

Ctrl+C: during a run -> cancel it (pending approval = deny), back to prompt.
        twice during a run -> hard exit. At the prompt -> exit.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any, TextIO

from twinloop.engines.base import Engine, ModelInfo, describe_model
from twinloop.events import ApprovalNeeded, Done, Error, Event, Text, ToolRequest, ToolResult
from twinloop.log import EventLog
from twinloop.session import run_task

ReadLine = Callable[[], Awaitable[str | None]]  # None = EOF

_TTY = sys.stdout.isatty()


def _c(code: str, s: str) -> str:
    return f"\033[{code}m{s}\033[0m" if _TTY else s


def summarize_input(tool: str, inp: dict[str, Any], limit: int = 300) -> str:
    for key in ("command", "file_path", "notebook_path", "url", "query", "pattern", "path"):
        if key in inp:
            s = str(inp[key])
            break
    else:
        s = json.dumps(inp, ensure_ascii=False)
    return s if len(s) <= limit else s[:limit] + "…"


def _preview(text: str, lines: int = 8, width: int = 200) -> str:
    rows = text.splitlines() or [""]
    out = [r[:width] for r in rows[:lines]]
    if len(rows) > lines:
        out.append(f"… ({len(rows) - lines} more lines)")
    return "\n".join("    " + r for r in out)


class Repl:
    def __init__(self, engine: Engine, log: EventLog, readline: ReadLine, out: TextIO = sys.stdout):
        self.engine = engine
        self.log = log
        self._readline = readline
        self.out = out
        self.running = False
        self.exit_requested = False
        self._sigints = 0
        self._interrupt = asyncio.Event()
        self._line_task: asyncio.Task | None = None

    # -- io ----------------------------------------------------------------

    def say(self, s: str = "") -> None:
        self.out.write(s + "\n")
        self.out.flush()

    async def read_line(self, prompt: str) -> str | None:
        """Read a line; returns None on EOF or Ctrl+C."""
        self.out.write(prompt)
        self.out.flush()
        if self._line_task is None or self._line_task.done():
            self._line_task = asyncio.ensure_future(self._readline())
        waiter = asyncio.ensure_future(self._interrupt.wait())
        try:
            await asyncio.wait({self._line_task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if self._interrupt.is_set() or not self._line_task.done():
            return None
        line = self._line_task.result()
        self._line_task = None
        return None if line is None else line.rstrip("\n")

    # -- signals -------------------------------------------------------------

    def on_sigint(self) -> None:
        self._sigints += 1
        if not self.running:
            self.exit_requested = True
            self._interrupt.set()
            return
        if self._sigints >= 2:
            self.say(_c("31", "\n^C again: hard exit"))
            self.log.write("exit", {"reason": "double ctrl+c"})
            self.log.close()
            os._exit(130)
        self.say(_c("33", "\n^C: cancelling (press again to force quit)"))
        self._interrupt.set()
        asyncio.get_running_loop().create_task(self.engine.cancel())

    # -- rendering -----------------------------------------------------------

    async def handle(self, ev: Event) -> None:
        match ev:
            case Text(text):
                self.say(text)
            case ToolRequest(_, name, inp):
                self.say(_c("36", f"→ {name}: {summarize_input(name, inp)}"))
            case ToolResult(_, output, is_error):
                self.say(_c("31" if is_error else "2", _preview(output)))
            case ApprovalNeeded():
                await self.ask(ev)
            case Error(message):
                self.say(_c("31", f"error: {message}"))
            case Done(reason, detail, model):
                extra = " ".join(x for x in (f"model={model}" if model else "", detail) if x)
                self.say(_c("2", f"[{reason}{' ' + extra if extra else ''}]"))

    async def ask(self, ev: ApprovalNeeded) -> None:
        self.say(_c("1;33", f"? {ev.tool} needs approval ({ev.reason})"))
        if ev.tool in ("Edit", "MultiEdit") and "old_string" in ev.input:
            self.say(_c("31", _preview("- " + str(ev.input.get("old_string", "")).replace("\n", "\n- "), 20)))
            self.say(_c("32", _preview("+ " + str(ev.input.get("new_string", "")).replace("\n", "\n+ "), 20)))
            self.say(f"    in {ev.input.get('file_path')}")
        elif ev.tool == "Write":
            self.say(f"    {ev.input.get('file_path')}")
            self.say(_preview(str(ev.input.get("content", "")), 20))
        else:
            self.say("    " + summarize_input(ev.tool, ev.input, 2000))
        ans = await self.read_line(_c("1;33", "  allow? [y/N] "))
        if ans is not None and ans.strip().lower() in ("y", "yes"):
            ev.approve()
        else:
            ev.deny()
            if ans is None:
                self.say("  (no answer: denied)")

    # -- models ----------------------------------------------------------------

    async def models(self, timeout: float = 30) -> list[ModelInfo] | None:
        """Engine's model list, or None if it can't tell (or Ctrl+C)."""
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
        return task.result()

    async def model_label(self) -> str:
        models = await self.models()
        if models is None:
            return f"{self.engine.model or 'default'} (could not list models)"
        return describe_model(self.engine.model, models)

    async def cmd_model(self, arg: str) -> None:
        models = await self.models()
        if not arg:
            self.say(f"model: {describe_model(self.engine.model, models or [])}")
            if models:
                current = self.engine.model or "default"
                for m in models:
                    mark = "*" if current in (m.id, m.resolved) else " "
                    res = f" → {m.resolved}" if m.resolved and m.resolved != m.id else ""
                    desc = f"  {m.description}" if m.description else ""
                    self.say(f" {mark} {m.id}{res}{desc}")
                self.say(_c("2", "  /model <name> to switch (applies to the next task)"))
            return
        known = models is not None and any(arg in (m.id, m.resolved) for m in models)
        if models is not None and not known and arg != "default":
            self.say(_c("33", f"  '{arg}' is not in this engine's list; trying it anyway"))
        self.engine.set_model(arg)
        self.log.write("model", {"model": self.engine.model})
        self.say(f"model: {describe_model(self.engine.model, models or [])}")

    async def command(self, line: str) -> bool:
        """Handle a /command. Returns False to exit."""
        cmd, _, arg = line.partition(" ")
        if cmd in ("/exit", "/quit"):
            return False
        if cmd == "/model":
            await self.cmd_model(arg.strip())
        elif cmd == "/help":
            self.say("  /model            show current model and options")
            self.say("  /model <name>     switch model (alias or full id; 'default' resets)")
            self.say("  /exit             quit (also Ctrl+D, or Ctrl+C at the prompt)")
        else:
            self.say(f"  unknown command {cmd}; try /help")
        return True

    # -- loop ------------------------------------------------------------------

    async def run_one(self, task: str) -> Done | None:
        self.running = True
        self._sigints = 0
        self._interrupt.clear()
        last: Done | None = None
        try:
            async for ev in run_task(self.engine, task, self.log):
                await self.handle(ev)
                if isinstance(ev, Done):
                    last = ev
        finally:
            self.running = False
            self._interrupt.clear()
        return last

    async def loop(self) -> None:
        self.say(_c("2", f"twinloop · engine: {self.engine.name} · model: {await self.model_label()}"))
        self.say(_c("2", f"log: {self.log.path} · /help · Ctrl+C cancels, Ctrl+C at prompt or Ctrl+D exits"))
        while not self.exit_requested:
            line = await self.read_line(_c("1", "\n> "))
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
        self.say("bye")
        if self._line_task and not self._line_task.done():
            self._line_task.cancel()
