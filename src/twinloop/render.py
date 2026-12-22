"""All terminal output (rich). Engine-agnostic: renders Events and model lists.

Never interpret engine/model text as rich markup: always pass Text objects or
renderables, never raw strings with markup enabled.
"""

from __future__ import annotations

import difflib
import json
import sys
from pathlib import PurePath
from typing import Any, TextIO

from rich.console import Console, Group
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from twinloop.engines.base import ModelInfo
from twinloop.events import ApprovalNeeded, Done, Error, Event, Text as TextEv, ToolRequest, ToolResult

THEME = "ansi_dark"
MAX_PREVIEW_LINES = 8
MAX_APPROVAL_LINES = 40

DONE_STYLE = {
    "completed": ("✓", "green"),
    "cancelled": ("■", "yellow"),
    "step_limit": ("■", "yellow"),
    "max_turns": ("■", "yellow"),
    "error": ("✗", "red"),
}


def summarize_input(tool: str, inp: dict[str, Any], limit: int = 300) -> str:
    for key in ("command", "file_path", "notebook_path", "url", "query", "pattern", "path"):
        if key in inp:
            s = str(inp[key])
            break
    else:
        s = json.dumps(inp, ensure_ascii=False)
    s = s.replace("\n", " ⏎ ")
    return s if len(s) <= limit else s[:limit] + "…"


def _clip(text: str, lines: int) -> tuple[str, int]:
    rows = text.splitlines()
    if len(rows) <= lines:
        return text, 0
    return "\n".join(rows[:lines]), len(rows) - lines


def _lexer_for(path: str) -> str:
    try:
        return Syntax.guess_lexer(path, code="") or "text"
    except Exception:
        return "text"


class Renderer:
    def __init__(self, out: TextIO | None = None):
        out = out or sys.stdout
        self.console = Console(file=out, highlight=False, soft_wrap=True, emoji=False)

    # -- primitives ------------------------------------------------------------

    def line(self, text: str = "", style: str = "") -> None:
        self.console.print(Text(text, style=style))

    def dim(self, text: str) -> None:
        self.line(text, "dim")

    def warn(self, text: str) -> None:
        self.line(text, "yellow")

    # -- events ------------------------------------------------------------------

    def text(self, text: str) -> None:
        self.console.print(Markdown(text))

    def tool_request(self, ev: ToolRequest) -> None:
        t = Text("⏺ ", style="cyan")
        t.append(ev.name, style="bold cyan")
        t.append("  " + summarize_input(ev.name, ev.input), style="cyan")
        self.console.print(t)

    def tool_result(self, ev: ToolResult) -> None:
        body, more = _clip(ev.output.rstrip() or "(no output)", MAX_PREVIEW_LINES)
        style = "red" if ev.is_error else "dim"
        t = Text()
        for i, row in enumerate(body.splitlines() or [""]):
            t.append(("  ⎿ " if i == 0 else "    ") + row[:200] + "\n", style=style)
        if more:
            t.append(f"    … {more} more lines\n", style="dim italic")
        self.console.print(t, end="")

    def approval(self, ev: ApprovalNeeded) -> None:
        inp = ev.input
        body: Any
        if ev.tool in ("Edit", "MultiEdit") and "old_string" in inp:
            old = str(inp.get("old_string", "")).splitlines(keepends=True)
            new = str(inp.get("new_string", "")).splitlines(keepends=True)
            diff = "".join(difflib.unified_diff(old, new, "before", "after", n=2))
            diff, more = _clip(diff.rstrip("\n") or "(no change)", MAX_APPROVAL_LINES)
            parts: list[Any] = [Text(str(inp.get("file_path", "")), style="bold"), Syntax(diff, "diff", theme=THEME)]
            if inp.get("replace_all"):
                parts.insert(1, Text("replace all occurrences", style="yellow"))
            if more:
                parts.append(Text(f"… {more} more lines", style="dim"))
            body = Group(*parts)
        elif ev.tool == "Write":
            path = str(inp.get("file_path", ""))
            content, more = _clip(str(inp.get("content", "")), MAX_APPROVAL_LINES)
            parts = [Text(path, style="bold"), Syntax(content, _lexer_for(path), theme=THEME, line_numbers=True)]
            if more:
                parts.append(Text(f"… {more} more lines", style="dim"))
            body = Group(*parts)
        elif ev.tool == "Bash" and "command" in inp:
            parts = [Syntax(str(inp["command"]), "bash", theme=THEME, word_wrap=True)]
            if inp.get("description"):
                parts.append(Text(str(inp["description"]), style="dim"))
            body = Group(*parts)
        else:
            body = Syntax(json.dumps(inp, indent=2, ensure_ascii=False), "json", theme=THEME, word_wrap=True)
        self.console.print(Panel(
            body,
            title=Text(f"{ev.tool} needs approval", style="bold yellow"),
            subtitle=Text(ev.reason + ("" if ev.can_remember else " · asks every time"), style="dim"),
            border_style="yellow",
            title_align="left",
            subtitle_align="left",
        ))

    def error(self, ev: Error) -> None:
        self.line(f"✗ error: {ev.message}", "bold red")

    def done(self, ev: Done) -> None:
        icon, color = DONE_STYLE.get(ev.reason, ("■", "yellow"))
        t = Text(f"{icon} {ev.reason.replace('_', ' ')}", style=f"bold {color}")
        bits = [b for b in (ev.model, ev.detail) if b]
        if bits:
            t.append("  " + " · ".join(bits), style="dim")
        self.console.print(t)

    # -- transcript (continuing an earlier conversation) --------------------------

    TRANSCRIPT_MAX_TURNS = 20

    def transcript(self, turns: list[Any], conversation_id: str) -> None:
        self.console.rule(Text(f"continuing conversation {conversation_id[:8]}", style="bold"), align="left", style="dim")
        hidden = max(0, len(turns) - self.TRANSCRIPT_MAX_TURNS)
        if hidden:
            self.dim(f"… {hidden} earlier task{'s' if hidden != 1 else ''}")
        for turn in turns[hidden:]:
            self.line()
            self.line("❯ " + turn.task, "bold cyan")
            for ev in turn.events:
                if isinstance(ev, TextEv):
                    self.text(ev.text)
                elif isinstance(ev, ToolRequest):
                    ok = turn.approvals.get(ev.id)
                    t = Text("⏺ ", style="dim cyan")
                    t.append(ev.name, style="cyan")
                    t.append("  " + summarize_input(ev.name, ev.input, 120), style="dim cyan")
                    if ok is False:
                        t.append("  denied", style="red")
                    self.console.print(t)
                elif isinstance(ev, Error):
                    self.error(ev)
                elif isinstance(ev, Done) and ev.reason != "completed":
                    self.done(ev)
        self.console.rule(Text("now", style="dim"), align="left", style="dim")

    # -- models ------------------------------------------------------------------

    def table(self, rows: list[tuple[str, str]]) -> None:
        t = Table(box=None, show_header=False, pad_edge=False)
        t.add_column(style="bold")
        t.add_column()
        for k, v in rows:
            t.add_row(k, Text(v))
        self.console.print(t)

    def models(self, current_label: str, current: str | None, models: list[ModelInfo] | None) -> None:
        self.line(f"model: {current_label}", "bold")
        if not models:
            return
        want = current or "default"
        table = Table(box=None, show_header=True, header_style="dim", pad_edge=False)
        table.add_column("")
        table.add_column("name")
        table.add_column("resolves to", style="dim")
        table.add_column("description", style="dim")
        for m in models:
            on = want in (m.id, m.resolved)
            table.add_row(
                Text("●" if on else " ", style="green"),
                Text(m.id, style="bold green" if on else ""),
                Text(m.resolved if m.resolved and m.resolved != m.id else ""),
                Text(m.description),
            )
        self.console.print(table)
        self.dim(":model <name> to switch (applies to the next task) · Tab completes names")
