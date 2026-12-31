"""All terminal output (rich). Engine-agnostic: renders Events and model lists.

Never interpret engine/model text as rich markup: always pass Text objects or
renderables, never raw strings with markup enabled.
"""

from __future__ import annotations

import difflib
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any, TextIO

from rich.console import Console, Group
from rich.control import ControlType
from rich.markdown import CodeBlock, Markdown
from rich.panel import Panel
from rich.segment import Segment
from rich.style import Style
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from twinloop import look, todo
from twinloop.browser import SAVED
from twinloop.engines.base import ModelInfo
from twinloop.events import (ApprovalNeeded, Done, Error, Event, MessageRead, QuestionAsked, Text as TextEv, ToolRequest, ToolResult,
                             Usage, reset_time)
from twinloop.folds import Fold, Folds, wrapped
from twinloop.policy_paths import shown as shown_name
from twinloop.review import HIDDEN as HIDES_TEXT
from twinloop.tail import Tail

THEME = "ansi_dark"
MAX_PREVIEW_LINES = 8     # of an output that is an error
FEW_LINES = 3             # of any other one: Ctrl+O has the rest
COUNT_ONLY = ("Read", "Grep", "Glob")  # what the agent looked at: how much is enough
ENDS_MATTER = ("Bash",)   # the result of a command is at its end
MAX_APPROVAL_LINES = 40
COLLAPSED_LINES = 8  # long actions: show this much; the summary covers the rest
MAX_CHANGED_FILES = 10  # in the approval box; v lists all
MAX_CHECKS = 6  # "lines worth checking" in the approval box
MAX_ALL_CHECKS = 60  # ... and after v; the diff marks every one of them
RISK_STYLE = {"high": ("✗", "bold red"), "medium": ("!", "yellow"), "low": ("·", "dim")}

DONE_STYLE = {
    "completed": ("✓", "green"),
    "cancelled": ("■", "yellow"),
    "step_limit": ("■", "yellow"),
    "max_turns": ("■", "yellow"),
    "error": ("✗", "red"),
}


def summarize_input(tool: str, inp: dict[str, Any], limit: int = 300) -> str:
    if tool in ("Browser", "Screen", "VM") and "action" in inp:  # open http://localhost:8000 · type e5 Ann · click 300,200
        inp = {k: v for k, v in inp.items() if k != "y"} | {"x": f"{inp['x']},{inp['y']}"} if {"x", "y"} <= set(inp) else inp
        plain = ("action", "url", "target", "text", "key", "command", "x", "image", "name", "path")
        inp = {"command": " ".join(str(v) if k in plain else f"{k}={v}" for k, v in inp.items())}
    if tool == "Question" and "question" in inp:
        inp = {"command": inp["question"]}
    if tool == "Todo" and (said := todo.brief(inp)) is not None:
        inp = {"command": said}
    if tool == "Skill":
        from twinloop.skills import brief  # it needs clean() from here

        if (said := brief(inp)) is not None:
            inp = {"command": said}
    # Of an MCP call you see all the inputs: what they mean is up to the server.
    for key in () if tool.startswith("mcp_") else ("command", "file_path", "notebook_path", "url", "query", "pattern", "path"):
        if key in inp:
            s = str(inp[key])
            break
    else:
        tasks = inp.get("tasks")
        if tool == "Subagents" and isinstance(tasks, list):
            s = f"{len(tasks)}: " + " · ".join(str(t) for t in tasks)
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


def _wrapped(element: Any, always: bool = True) -> Any:
    """This markdown element with its long lines wrapped, between words. The
    console leaves wrapping to the terminal, which breaks a line in the middle
    of a word and cuts blocks with a width of their own at the edge. always
    False: only on a terminal, so a file or a pipe gets a paragraph as one line."""

    class Wrapped(element):
        def __rich_console__(self, console: Console, options: Any) -> Any:
            if not always and not console.is_terminal:
                yield from super().__rich_console__(console, options)
                return
            opts = options.update(no_wrap=False, overflow="fold")
            yield from _no_spaces_at_the_end(self._parts(console, opts))

        def _parts(self, console: Console, opts: Any) -> Any:
            for part in super().__rich_console__(console, opts):
                if isinstance(part, Segment):  # already rendered, such as a list's bullets
                    yield part
                else:
                    yield from console.render(part, opts)

    return Wrapped


def _no_spaces_at_the_end(segments: Any) -> Any:
    """Without the spaces rich fills a wrapped line with: you would copy them."""
    row: list[Segment] = []

    def out() -> Any:
        while row and not row[-1].control and not row[-1].text.strip(" ") and not _drawn(row[-1].style):
            row.pop()
        if row and not row[-1].control and not _drawn(row[-1].style):
            row[-1] = Segment(row[-1].text.rstrip(" "), row[-1].style)
        yield from row
        row.clear()

    for seg in segments:
        if seg.control or "\n" not in seg.text:
            row.append(seg)
            continue
        *before, last = seg.text.split("\n")
        for text in before:
            if text:
                row.append(Segment(text, seg.style))
            yield from out()
            yield Segment.line()
        if last:
            row.append(Segment(last, seg.style))
    yield from out()


def _drawn(style: Any) -> bool:
    """Does a space in this style show?"""
    return bool(style) and (style.bgcolor is not None or bool(style.reverse) or bool(style.underline) or bool(style.strike))


ERASE_TO_END = "\x1b[K"  # in the color that is on: the block reaches the edge without spaces that would be copied
BAR = "│ "  # the mark: before every screen line of text that isn't twinloop's own (a model's words, a program's output)
CODE_ROW = Segment("", Style(meta={"twinloop": "code"}))  # before a line of a code block that is shown as typed: nothing visible


def has_backgrounds(console: Console) -> bool:
    """Can a code block be told by its background here? Else its lines get the bar too."""
    return bool(console.is_terminal and not console.no_color and console.color_system is not None)


class _Marked:
    """A model's words: the bar before every line on the screen, so that none
    of it can pass for a line of twinloop's own. A code block keeps nothing in
    front of its lines, so that what you copy is what was written: there the
    mark is its background, which reaches from edge to edge and which no line
    of twinloop's has. Where no background can be drawn, its lines get the bar
    too, broken by us so that every row has one."""

    def __init__(self, inner: Any, lead: str = ""):
        self.inner, self.lead = inner, lead

    def __rich_console__(self, console: Console, options: Any) -> Any:
        bar = Segment(self.lead + BAR, Style(dim=True))
        room = max(12, options.max_width - len(self.lead + BAR))
        backgrounds = has_backgrounds(console)
        lines = list(Segment.split_lines(console.render(self.inner, options.update(width=room))))
        while lines and not "".join(s.text for s in lines[-1] if not s.control).strip():
            lines.pop()
        for line in lines:
            code = any(s is CODE_ROW for s in line)
            whole = bool(line) and line[0] is CODE_ROW  # not inside a list or a quote, which put something before it
            line = [s for s in line if s is not CODE_ROW]
            if whole and backgrounds:
                yield from line
                yield Segment.line()
                continue
            rows = [line]
            if code and console.is_terminal:  # no background to tell it by: every row of a long line needs the bar
                rows = _folded(line, room)
            for row in rows:
                yield bar if any(s.text.strip() for s in row if not s.control) else Segment((self.lead + BAR).rstrip(), Style(dim=True))
                yield from row
                yield Segment.line()


def _folded(line: list[Segment], width: int) -> list[list[Segment]]:
    """One long line as rows of at most this width, cut anywhere: nothing is lost."""
    from rich.cells import cell_len

    rows: list[list[Segment]] = [[]]
    used = 0
    for seg in line:
        if seg.control:
            continue
        text = seg.text
        while text:
            if used >= width:
                rows.append([])
                used = 0
            part = Segment(text, seg.style).split_cells(width - used)[0] if cell_len(text) > width - used else Segment(text, seg.style)
            if not part.text:  # a wide character that doesn't fit the rest of the row
                rows.append([])
                used = 0
                continue
            rows[-1].append(part)
            used += cell_len(part.text)
            text = text[len(part.text):]
    return rows


class _Code(CodeBlock):
    """A code block. as_typed (a reply): on a background of its own, with
    nothing in front of a line and no line breaks of ours: the terminal wraps
    a long line, so what you copy is what was written. Else (inside a quote,
    which needs lines of a known width) wrapped by us, without a background."""

    as_typed = False

    @classmethod
    def create(cls, markdown: Any, token: Any) -> Any:
        block = super().create(markdown, token)
        block.as_typed = getattr(markdown, "code_as_typed", False)
        return block

    def __rich_console__(self, console: Console, options: Any) -> Any:
        code = str(self.text).rstrip()
        if not self.as_typed:
            yield Syntax(code, self.lexer_name, theme=THEME, word_wrap=True)
            return
        text = Syntax(code, self.lexer_name, theme=look.CODE[0], background_color=look.CODE[1]).highlight(code)
        text.expand_tabs(4)
        text.rstrip()
        colors = has_backgrounds(console)
        for row in text.split("\n", allow_blank=True):
            row.end = ""
            yield CODE_ROW
            yield from row.render(console)
            if colors:
                yield Segment(ERASE_TO_END, text.style if isinstance(text.style, Style) else None, [(ControlType.ERASE_IN_LINE, 0)])
            yield Segment.line()


class _Markdown(Markdown):
    elements = {**Markdown.elements,
                **{k: _wrapped(Markdown.elements[k]) for k in Markdown.elements if k not in ("paragraph_open", "fence", "code_block")},
                "paragraph_open": _wrapped(Markdown.elements["paragraph_open"], always=False),
                "fence": _Code, "code_block": _Code}

    def __init__(self, markup: str, code_as_typed: bool = False, **how: Any):
        self.code_as_typed = code_as_typed
        super().__init__(markup, code_theme=THEME, **how)


# No background in a reply but that of a code block: only your own messages have another (look.py).
NO_BACKGROUND = Theme({"markdown.code": "bold cyan", "markdown.code_block": "cyan"})


class _Screen:
    """The output file. While an input box is open during a task, `above`
    prints over the box (inputs.PromptInput.print_above); it returns False
    when no box is open."""

    def __init__(self, out: TextIO):
        self._out = out
        self.above: Any = None  # Callable[[Callable[[], None]], bool] | None
        self.tail: Tail | None = None  # the last rows on the screen, for the input box (tail.py)
        try:
            if out.isatty():
                os.get_terminal_size(out.fileno())
                self.tail = Tail()
        except (OSError, ValueError, AttributeError):
            pass

    def _seen(self, s: str) -> None:
        if self.tail is not None:
            try:
                self.tail.feed(s, os.get_terminal_size(self._out.fileno()).columns)
            except (OSError, ValueError):
                self.tail.forget()

    def write(self, s: str) -> int:
        def put() -> None:
            self._out.write(s)
            self._out.flush()
            self._seen(s)

        if s and (self.above is None or not self.above(put)):
            self._out.write(s)
            self._seen(s)
        return len(s)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._out, name)


@dataclass
class _Call:
    """A tool call that is shown but not printed yet: the same one may follow."""

    id: str
    name: str
    what: str
    result: ToolResult | None = None


EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def _alike(a: _Call, b: _Call) -> bool:
    """Shown as one line with a count: the same call with the same outcome.
    For edits of one file, every success counts as the same outcome."""
    if (a.name, a.what) != (b.name, b.what):
        return False
    if a.name in EDITS and not any(c.result and c.result.is_error for c in (a, b)):
        return True
    return (a.result is None) == (b.result is None) and (
        a.result is None or b.result is None
        or (a.result.output, a.result.is_error) == (b.result.output, b.result.is_error))


def _runs(calls: list[_Call]) -> list[list[_Call]]:
    out: list[list[_Call]] = []
    for c in calls:
        if out and _alike(out[-1][-1], c):
            out[-1].append(c)
        else:
            out.append([c])
    return out


def _result_of(run: list[_Call]) -> ToolResult | None:
    """The output to show under a run. Several edits each have their own, so
    none is shown (:diff has them all)."""
    if len(run) > 1 and run[0].name in EDITS and not (run[0].result and run[0].result.is_error):
        return None
    return run[0].result


def preview(text: str, most: int, end: bool = False, prefix: str = "    ") -> tuple[list[str], str]:
    """The first or last lines, and what to say about the rest (or "").
    One line more is shown rather than announced."""
    lines = text.splitlines() or [""]
    few = lines if len(lines) <= most + 1 else lines[-most:] if end else lines[:most]
    note = f"… {len(lines) - len(few)} {'earlier' if end else 'more'} lines" if len(few) < len(lines) else \
        "… long lines are cut" if any(len(s) > 200 for s in few) else ""
    return [prefix + (s if len(s) <= 200 else s[:200] + "…") for s in few], note


OUT = "  " + BAR      # before each row of an output
OUT_FAILED = "✗ " + BAR  # before the first row of one that failed
OURS = "  ⎿ "          # before a line of twinloop's own about an output: how long it is, that there is none


def _result_rows(name: str, ev: ToolResult) -> tuple[list[str], str]:
    """The rows of an output, each behind the bar, and what to say about the
    rest. No rows: the note is all there is to show."""
    text = ev.output.rstrip()
    if not text:
        return [], "✗ failed, without output" if ev.is_error else "(no output)"
    if name in COUNT_ONLY and not ev.is_error and (n := len(text.splitlines())) > 1:
        return [], f"{n} lines"
    if name in ("Browser", "Screen", "VM") and not ev.is_error and any(x.startswith(SAVED) for x in text.splitlines()):
        return [OUT + cut(text.splitlines()[0], 200)], "the picture"  # Ctrl+O has where it is
    rows, note = preview(text, MAX_PREVIEW_LINES if ev.is_error else FEW_LINES, name in ENDS_MATTER, OUT)
    return [(OUT_FAILED if ev.is_error else OUT) + rows[0][len(OUT):], *rows[1:]], note


LIVE_STYLE = {"reply": "", "thinking": "dim italic", "activity": "cyan", "detail": "dim",
              "toolname": "bold cyan", "tool": "cyan", "count": "bold", "error": "red"}
THINKING_LINES = 5
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
LiveRow = list[tuple[str, str]]  # (one of LIVE_STYLE or "queued", text) pieces of one screen line
YOU = " you "
SENT = "❯ "


class Renderer:
    _live = False  # a task runs and its progress is shown

    def __init__(self, out: TextIO | None = None):
        self.screen = _Screen(out or sys.stdout)
        self.console = Console(file=self.screen, highlight=False, soft_wrap=True, emoji=False, theme=NO_BACKGROUND)  # type: ignore[arg-type]
        self.queued: list[str] = []  # your messages the agent hasn't read yet
        self._held: list[_Call] = []  # the latest tool calls, while the same one may follow
        self._printed: dict[str, _Call] = {}  # calls printed before their result came
        self.folds = Folds()
        self.step: Callable[[], str] = lambda: ""  # where the agent is in its task list, for the live line: 3 of 7: write the tests
        self.unfold = ":show"  # how you see the rest of a folded output

    # -- primitives ------------------------------------------------------------

    def line(self, text: str = "", style: str = "") -> None:
        self.flush()
        # On a terminal the line is broken between words, by us: the terminal itself breaks it anywhere.
        self.console.print(Text(clean(text), style=style), soft_wrap=not self.console.is_terminal)

    def to_copy(self, text: str) -> None:
        """A line you are meant to copy, such as a command: never broken by us, so it copies in one piece."""
        self.flush()
        self.console.print(Text(clean(text)), soft_wrap=True)

    def dim(self, text: str) -> None:
        self.line(text, "dim")

    def warn(self, text: str) -> None:
        self.line(text, "yellow")

    # -- events ------------------------------------------------------------------

    def text(self, text: str) -> None:
        self._partial = ""  # the finished text replaces the live preview
        self._thinking_over()
        self.flush()
        self.console.print(_Marked(_Markdown(keep_line_breaks(clean(text)), code_as_typed=True)))

    def text_over(self) -> None:
        """Reply text ended that isn't printed."""
        self._partial = ""
        self._thinking_over()

    def user_message(self, text: str) -> None:
        """What you sent: a block as wide as the screen. Nothing else that is
        printed has a background (look.py)."""
        self.flush()
        if not self.console.is_terminal:  # a pipe or a file: as you wrote it
            self.console.print(Text(YOU + SENT + clean(text).replace("\n", "\n" + " " * len(YOU + SENT))))
            return
        width = self.console.width
        rows = [_filled(row, width) for row in self._your_rows(SENT, text, width)]
        self.console.print(Text("\n".join(rows), style=look.for_rich("mine")))

    def _your_rows(self, mark: str, text: str, width: int) -> list[str]:
        """Your words in full, wrapped, with who says them in front."""
        out: list[str] = []
        lines = clean(text).strip("\n").expandtabs(4).split("\n")
        for i, line in enumerate(lines):
            # The mark counts as part of the first word, so a long one doesn't leave it alone on its line.
            held = "x" * len(mark) if i == 0 else ""
            for w in Text(held + line).wrap(self.console, max(12, width - len(YOU + SENT) - 1)) or [Text("")]:
                row = w.plain.rstrip()
                out.append(YOU + mark + row[len(mark):] if not out else " " * len(YOU + SENT) + row)
        return out

    def text_delta(self, piece: str) -> None:
        """Reply text as it's written: shown live above the activity line,
        then replaced by the formatted text when it's complete."""
        if self._live:
            self._thinking_over()
            self._partial += clean(piece)

    def _thinking_over(self) -> None:
        self._is_thinking = False
        self._thought = bool(getattr(self, "_thinking", ""))  # what's shown is from an earlier round

    def thinking_delta(self, piece: str) -> None:
        """The model's thinking: its last lines, small, above the activity
        line. They stay while it replies and its tools run, because the text
        often comes only when the thinking is over. Empty: still thinking."""
        if self._live:
            self._is_thinking = True
            if self._thought and piece:  # the text of a new round replaces the last one's
                self._thinking, self._thought = "", False
            self._thinking = (self._thinking + clean(piece))[-4000:]

    def tool_request(self, ev: ToolRequest) -> None:
        call = _Call(ev.id, ev.name, summarize_input(ev.name, ev.input))
        if not self._live:
            self._print_calls([call])
            return
        self._thinking_over()
        self._doing[ev.id] = f"{ev.name} {summarize_input(ev.name, ev.input, 60)}"
        if self._held and (self._held[-1].name, self._held[-1].what) != (call.name, call.what):
            self.flush()
        self._held.append(call)

    def tool_result(self, ev: ToolResult) -> None:
        if self._live:
            self._doing.pop(ev.id, None)
        call = next((c for c in self._held if c.id == ev.id), None)
        if call is None:  # its request is printed already
            call = self._printed.pop(ev.id, None) or _Call(ev.id, "", "output")
            self._print_result(call, ev)
            return
        call.result = ev
        # A different outcome than the calls before it: those are complete.
        while len(runs := _runs(self._held)) > 1 and all(c.result for c in runs[0]):
            del self._held[:len(runs[0])]
            self._print_calls(runs[0])

    def flush(self) -> None:
        """Print the tool calls that are still held back in the live view.
        Everything else that prints calls this first, to keep the order."""
        held, self._held = self._held, []
        for run in _runs(held):
            self._print_calls(run)

    def _print_calls(self, run: "list[_Call]") -> None:
        for t in self._call_rows(run[0].name, run[0].what, f"  ×{len(run)}" if len(run) > 1 else ""):
            self.console.print(t, soft_wrap=True)
        if (result := _result_of(run)) is not None:
            self._print_result(run[0], result)
        for c in run:
            if c.result is None:
                self._printed[c.id] = c

    def _print_result(self, call: _Call, ev: ToolResult) -> None:
        rows, note = _result_rows(call.name, ev)
        for row in self._with_note(call.name, rows, note):
            self._row(row, "red" if ev.is_error else "dim")
        if note and rows or note.endswith(" lines"):
            self.folds.add(f"{call.name}  {call.what}".strip(), ev.output, ev.is_error)

    def _row(self, row: str, style: str) -> None:
        """One row of an output or one line about it. An output's row that is
        wider than the screen goes on behind the bar, so no screen line of it
        is without one."""
        lead = next((x for x in (OUT, OUT_FAILED) if row.startswith(x)), "")
        if not lead or not self.console.is_terminal:
            self.console.print(Text(row, style=style), soft_wrap=not self.console.is_terminal)
            return
        parts = wrapped(row[len(lead):], max(12, self.console.width - len(OUT) - 1))
        for n, part in enumerate(parts):
            self.console.print(Text((lead if n == 0 else OUT) + part, style=style), soft_wrap=True)

    def _call_rows(self, name: str, what: str, count: str = "", dim: bool = False) -> list[Text]:
        """A tool call: twinloop's line with the tool's name, and what the
        agent called it with. What doesn't fit goes on behind the bar, because
        those words are the agent's, and a row of them alone could say anything."""
        look_ = ("dim cyan", "cyan", "dim cyan") if dim else ("cyan", "bold cyan", "cyan")
        head = Text("⏺ ", style=look_[0]).append(name, style=look_[1])
        room = self.console.width - len(OUT) - 1
        if not self.console.is_terminal or len(name) + 4 + len(what) + len(count) <= self.console.width - 1:
            return [head.append("  " + what, style=look_[2]).append(count, style="bold")]
        first = max(8, self.console.width - 1 - len(name) - 4)
        start = wrapped(what, first)[0]
        parts = [start, *wrapped(what[len(start):], max(12, room))]
        rows = [head.append("  " + parts[0], style=look_[2])] + [Text(OUT, style="dim").append(part, style=look_[2]) for part in parts[1:]]
        if count:
            rows[-1].append(count, style="bold")
        return rows

    def _with_note(self, name: str, rows: list[str], note: str) -> list[str]:
        """The rows with twinloop's own line about them: before them if the end is shown, else after."""
        if not note:
            return rows
        if not rows:
            return [OURS + note + (f" · {self.unfold}" if note.endswith(" lines") else "")]
        note = f"{note} · {self.unfold}"
        return [OURS + note, *rows] if name in ENDS_MATTER else [*rows, "    " + note]

    def output(self, title: str, text: str, most: int = MAX_PREVIEW_LINES) -> None:
        """The end of a command's output, for a report. The rest is folded."""
        self.flush()
        if not clean(text).strip():
            self.dim("    it printed nothing")  # twinloop's own words: no bar
            return
        rows, note = preview(clean(text).strip(), most, end=True, prefix=OUT)
        if note:
            self.dim(f"    {note} · {self.unfold}")
            self.folds.add(title, text)
        for row in rows:
            self._row(row, "dim")

    def quote(self, title: str, text: str, most: int = MAX_PREVIEW_LINES, whole: str = "") -> None:
        """What a model says, inside a report of twinloop's own: a bar in
        front of every line on the screen, so none of it can pass for
        twinloop's words. whole: what unfolding shows, if that's more."""
        self.flush()
        opts = self.console.options.update(width=max(20, self.console.width - 5), no_wrap=False, overflow="fold")
        md = _Markdown(keep_line_breaks(clean(text).strip()), hyperlinks=False)
        lines = self.console.render_lines(md, opts, pad=False)
        while lines and not "".join(s.text for s in lines[-1]).strip():
            lines.pop()
        while lines and not "".join(s.text for s in lines[0]).strip():
            lines.pop(0)
        few = lines if len(lines) <= most + 1 else lines[:most]
        for line in few:
            row = Text.assemble(*((seg.text, seg.style or "") for seg in line if not seg.control))
            row.rstrip()
            self.console.print(Text.assemble(("  │ ", "dim"), row))
        whole = whole or text
        if len(few) < len(lines) or whole.strip() != text.strip():
            note = f"… {len(lines) - len(few)} more lines" if len(few) < len(lines) else "… all of it"
            self.dim(f"    {note} · {self.unfold}")
            self.folds.add(title, whole)

    def words(self, lead: str, text: str, style: str = "") -> None:
        """A model's plain text, all of it and exactly as it is: lead and a bar
        in front of every line on the screen."""
        self.flush()
        for n, row in enumerate(self.word_rows(lead, text)):
            self.console.print(Text.assemble((" " * len(lead) if n else lead, style), ("│ ", "dim"), row))

    def word_rows(self, lead: str, text: str) -> list[str]:
        """The lines on the screen that words() makes of it."""
        room = max(12, self.console.width - len(lead) - 3)
        return [row.plain.rstrip() for line in clean(text).strip("\n").expandtabs(4).split("\n")
                for row in Text(line).wrap(self.console, room, no_wrap=False, overflow="fold") or [Text("")]]

    def question(self, question: str, choices: list[str], how: str) -> None:
        """What the agent asks you. No box, no yellow or red: that is what
        approvals look like. how: twinloop's own line about answering."""
        self.line()
        self.line("? The agent asks you", "bold magenta")
        self.choices(question, choices)
        self.dim(f"  {how}")
        self.dim("  the words after a bar are the agent's · an answer approves nothing")

    def choices(self, question: str, choices: list[str]) -> None:
        self.words("  ", question)
        for n, text in enumerate(choices, 1):
            self.words(f"  {n} ", text, "bold magenta")

    def todo(self, title: str, rows: list[tuple[str, str]]) -> None:
        """The agent's task list, with a bar in front of its words."""
        self.line(title, "bold")
        for mark, text in rows:
            self.words(f"  {mark} ", text, "green" if mark[0] == todo.MARKS[todo.DONE] else "bold cyan" if mark[0] == todo.MARKS[todo.DOING] else "")

    def show_fold(self, fold: Fold) -> None:
        self.line(fold.title, "bold red" if fold.error else "bold cyan")
        for row in fold.rows(max(20, self.console.width - 5)):
            self.console.print(Text("  │ ", style="dim").append(row, style=""))

    def _held_rows(self, width: int, room: int) -> list[LiveRow]:
        """The held tool calls, looking as they will when they're printed."""
        out: list[LiveRow] = []
        for run in _runs(self._held):
            name, count = f"⏺ {run[0].name}", f"  ×{len(run)}" if len(run) > 1 else ""
            what = _fit(f"  {run[0].what}", max(0, width - len(name) - len(count) - 1))
            out.append([("toolname", name), ("tool", what), ("count", count)])
            if (result := _result_of(run)) is not None:
                rows = self._with_note(run[0].name, *_result_rows(run[0].name, result))
                kind = "error" if result.is_error else "detail"
                out += [[(kind, _fit(row, width - 1))] for row in rows]
        return out[:max(0, room)]

    def approval(self, ev: ApprovalNeeded, hidden_chars: bool = False, full: bool = False) -> None:
        """The approval box: first what it does (twinloop's own analysis), then
        the action itself. Long actions are collapsed unless full=True, so the
        summary is what you read."""
        self.flush()
        inp = ev.input
        limit = 10_000 if full else (COLLAPSED_LINES if ev.long else MAX_APPROVAL_LINES)
        body: Any
        if ev.tool in ("Edit", "MultiEdit") and "old_string" in inp:
            old = str(inp.get("old_string", "")).splitlines(keepends=True)
            new = str(inp.get("new_string", "")).splitlines(keepends=True)
            diff = "".join(difflib.unified_diff(old, new, "before", "after", n=2))
            diff, more = _clip(diff.rstrip("\n") or "(no change)", limit)
            parts: list[Any] = [Text(shown_name(str(inp.get("file_path", ""))), style="bold"), Syntax(diff, "diff", theme=THEME, word_wrap=True)]
            if inp.get("replace_all"):
                parts.insert(1, Text("replace all occurrences", style="yellow"))
        elif ev.tool == "Write":
            path = str(inp.get("file_path", ""))
            content, more = _clip(str(inp.get("content", "")), limit)
            parts = [Text(shown_name(path), style="bold"), Syntax(content, _lexer_for(path), theme=THEME, line_numbers=True, word_wrap=True)]
        elif ev.tool == "Bash" and "command" in inp:
            cmd, more = _clip(str(inp["command"]), limit)
            parts = [Syntax(cmd, "bash", theme=THEME, word_wrap=True)]
            if inp.get("run_in_background"):
                parts.append(Text("keeps running in the background after this step", style="yellow"))
            if inp.get("description"):
                parts.append(Text("the agent says: " + shown_name(str(inp["description"])), style="dim italic"))
        else:
            js, more = _clip(json.dumps(inp, indent=2, ensure_ascii=False), limit)
            parts = [Syntax(js, "json", theme=THEME, word_wrap=True)]
        if more:
            parts.append(Text(f"… {more} more lines hidden" + ("; press v to show all" if ev.long else ""),
                              style="dim"))
        head: list[Any] = []
        if hidden_chars:
            head.append(Text("⚠ contains hidden control characters, shown as \\x.. below. "
                             "They are part of what will run.", style="bold red"))
        if ev.about:
            head += [Text("\n".join(shown_name(line) for line in ev.about), style="bold"), Text("")]
        notes = [(lvl, n) for lvl, n in ev.notes][:6]
        if notes:
            t = Text()
            for i, (lvl, note) in enumerate(notes):
                mark, style = RISK_STYLE.get(lvl, RISK_STYLE["low"])
                t.append(("\n" if i else "") + f"{mark} {shown_name(note)}", style=style)
            if len(ev.notes) > len(notes):
                t.append(f"\n  … and {len(ev.notes) - len(notes)} more", style="dim")
            if ev.changes:
                shown = ev.changes if full else ev.changes[:MAX_CHANGED_FILES]
                t.append("\nChanged files:", style="bold")
                for path, what in shown:
                    t.append(f"\n  {shown_name(path)}", style="bold").append(f"  {what}", style="dim")
                if len(ev.changes) > len(shown):
                    t.append(f"\n  … and {len(ev.changes) - len(shown)} more", style="dim")
                t.append("\n")
                t.append_text(self._worth_checking(ev._checks, MAX_ALL_CHECKS if full else MAX_CHECKS))
                if ev.about:
                    t.append("\nThat's the difference from what is there now. Say yes only if all of it may be read there.", style="bold")
                elif not ev.sandboxed:
                    t.append("\nIt runs with full access to your computer and your logins. Say yes only if these "
                             "changes look right to you.", style="bold")
                if not full:
                    t.append("\nPress v to read the changes (you get more time), n if you're not sure.", style="bold")
            head += [t, Text("")]
        if ev.sandboxed:
            head.append(Text("runs in the box, not on your computer", style="green"))
        if ev.line:
            parts.append(Text(f"to never be asked for exactly this command: {shown_name(ev.line)} under [doors] in your settings (:config) · t writes it for you", style="dim"))
        body = Group(*head, *parts)
        level = ev.risk if ev.risk in RISK_STYLE else "low"
        color = {"high": "red", "medium": "yellow", "low": "yellow"}[level]
        title = Text(f"{ev.tool} needs approval", style=f"bold {color}")
        if level != "low":
            title.append(f" · {level.upper()} RISK", style=f"bold {color}")
        self.console.print(Panel(
            body,
            title=title,
            subtitle=Text(ev.reason + ("" if ev.can_remember else " · asks every time"), style="dim"),
            border_style=color,
            title_align="left",
            subtitle_align="left",
        ), soft_wrap=False)  # the console's own setting would cut long lines at the edge, unseen

    @staticmethod
    def _worth_checking(checks: "list[Any] | None", room: int) -> Text:
        """The changed lines that could do harm (review.py). Always says that
        finding nothing proves nothing."""
        from twinloop.review import count_kinds, pick

        t = Text()
        if checks is None:
            return t.append("twinloop couldn't look through these changes for you: read them all.", style="yellow")
        if not checks:
            return t.append("No changed line looks like it uses the network, other programs, your home folder or "
                            "hidden text. That's only a search for known patterns, not proof that it's safe.", style="dim")
        t.append("Lines worth checking", style="bold")
        t.append(" (a search for known patterns: it can miss things)", style="dim")
        shown = pick(checks, room)
        for c in shown:
            t.append(f"\n  {shown_name(c.path)}" + (f":{c.line}" if c.line else ""), style="bold")
            t.append(f"  {c.why}", style="red" if c.why == HIDES_TEXT else "yellow")
            if c.text:
                t.append(f"\n      {cut(c.text.strip(), 160)}")
        if len(checks) > len(shown):
            rest = [c for c in checks if c not in shown]
            t.append(f"\n  … and {len(checks) - len(shown)} more: {count_kinds(rest)}", style="dim")
        return t

    def worth_checking(self, checks: "list[Any]") -> None:
        self.flush()
        self.console.print(self._worth_checking(checks, MAX_ALL_CHECKS), soft_wrap=False)

    def error(self, ev: Error) -> None:
        self.line(f"✗ error: {ev.message}", "bold red")

    # -- live activity line while a task runs (terminals only) --------------------

    def start_activity(self, hosted: bool = False) -> None:
        """hosted: the input box stays open and shows live_rows() itself."""
        import time

        from rich.live import Live

        self._started = time.monotonic()
        self._usage: Usage | None = None
        self._partial = self._thinking = ""
        self._is_thinking = self._thought = False
        self._doing:dict[str, str] = {}  # tool calls in progress
        self._status = None
        self._live = hosted or self.console.is_terminal
        if self._live and not hosted:
            self._status = Live(_Activity(self), console=self.console, transient=True, refresh_per_second=12.5,
                                vertical_overflow="crop")
            self._status.start()

    def doing(self, what: str) -> None:
        """Something of twinloop's own, on the activity line."""
        self._doing["twinloop"] = what

    def usage(self, ev: Usage) -> None:
        self._usage = ev

    def pause_activity(self) -> None:
        if getattr(self, "_status", None) is not None:
            self._status.stop()

    def resume_activity(self) -> None:
        if getattr(self, "_status", None) is not None:
            self._status.start()

    def stop_activity(self) -> None:
        self._live = False
        if getattr(self, "_status", None) is not None:
            self._status.stop()
            self._status = None
        self.flush()

    def live_rows(self, width: int, height: int) -> list[LiveRow]:
        """What's going on right now, at most `height` lines: the latest tool
        call, the reply being written or the latest thinking, what's running,
        and your messages that are still waiting, in full."""
        if not self._live:
            return []
        waiting = self._queued_rows(width)
        fits = max(1, height - 3)  # a blank line, the activity line and one line of the rest
        if len(waiting) > fits:  # only when the screen is too small for them
            waiting = waiting[:fits - 1] + [f"{' ' * len(YOU)}… {len(waiting) - fits + 1} more lines (the agent gets all of it)"]
        below: list[LiveRow] = [self._activity_row(width), *([("queued", _filled(s, width))] for s in waiting)]
        room = max(1, height - len(below) - 2)
        held = self._held_rows(width, room)
        room -= len(held)
        above: list[LiveRow] = []
        if self._thinking.strip() and room > 0:
            text = "\n".join(s for s in self._thinking.replace("**", "").splitlines() if s.strip())
            above = [[("detail", BAR), ("thinking", s)] for s in self._tail(text, width - len(BAR), min(room, THINKING_LINES))]
            room -= len(above)
        if self._partial and room > 0:
            above += [[("detail", BAR), ("reply", s)] for s in self._tail(self._partial, width - len(BAR), room)] + [[("", "")]]
        return [*held, [("", "")], *above, *below]

    def _queued_rows(self, width: int) -> list[str]:
        """Your waiting messages, complete, wrapped to the width."""
        n = len(self.queued)
        return [row for i, text in enumerate(self.queued, 1)
                for row in self._your_rows(f"↳ queued {i} of {n}: " if n > 1 else "↳ queued: ", text, width)]

    def _tail(self, text: str, width: int, lines: int) -> list[str]:
        """The last lines of `text`, wrapped to the width."""
        out: list[str] = []
        for line in reversed(text[-8000:].expandtabs(4).splitlines()):
            wrapped = [w.plain.rstrip() for w in Text(line).wrap(self.console, max(10, width - 1))] or [""]
            out = wrapped + out
            if len(out) >= lines:
                break
        return out[-lines:]

    def _activity_row(self, width: int) -> LiveRow:
        import time

        now = time.monotonic()
        secs = int(now - self._started)
        if self._doing:
            what = "Running " + list(self._doing.values())[-1]
        elif self._is_thinking:
            what = "Thinking"
        else:
            what = "Working"
        bits = [_elapsed(secs)]
        u = getattr(self, "_usage", None)
        if u is not None:
            bits.append(f"↑ {tokens(u.input_tokens + u.cache_read_tokens + u.cache_write_tokens)} ↓ {tokens(u.output_tokens)} tokens")
            if (pct := context_percent(u)) is not None:
                bits.append(f"context {pct}%")
        bits.append("Ctrl+C to cancel")
        if step := self.step():  # the tool that runs is shown above; the step gets half of the line before the numbers do
            from rich.cells import cell_len

            what = step
            room = width - 2 - min(cell_len(what) + 3, width // 2)
            while len(bits) > 2 and len(" · ".join(bits)) + 3 > room:
                del bits[-2]
        detail = _fit(" (" + " · ".join(bits) + ")", max(0, width - 14))
        spin = SPINNER[int(now * 12.5) % len(SPINNER)]
        return [("activity", _fit(f"{spin} {what}…", max(12, width - len(detail) - 1))), ("detail", detail)]

    def done(self, ev: Done) -> None:
        icon, color = DONE_STYLE.get(ev.reason, ("■", "yellow"))
        t = Text(f"{icon} {ev.reason.replace('_', ' ')}", style=f"bold {color}")
        u = getattr(self, "_usage", None)
        used = (f"{tokens(u.input_tokens + u.cache_read_tokens + u.cache_write_tokens)} in · "
                f"{tokens(u.output_tokens)} out") if u is not None else ""
        bits = [b for b in (ev.model, used, ev.detail) if b]
        if bits:
            t.append("  " + " · ".join(bits), style="dim")
        self.console.print(t)
        if ev.limit:
            when = f"it resets at {reset_time(ev.resets_at)}" if ev.resets_at else "when it resets isn't known"
            self.console.print(Text(f"  the usage limit of your plan was hit: {when}", style="yellow"))

    # -- transcript (continuing an earlier conversation) --------------------------

    TRANSCRIPT_MAX_TURNS = 20

    def transcript(self, turns: list[Any], conversation_id: str, reading: bool = False) -> None:
        """reading: you only look at it, so all of it."""
        title = f"{'earlier' if reading else 'continuing'} conversation {clean(conversation_id[:8])}"
        self.console.rule(Text(title, style="bold"), align="left", style="dim")
        hidden = 0 if reading else max(0, len(turns) - self.TRANSCRIPT_MAX_TURNS)
        if hidden:
            self.dim(f"… {hidden} earlier task{'s' if hidden != 1 else ''}")
        for turn in turns[hidden:]:
            self.line()
            self.user_message(turn.task)
            last: tuple[tuple[str, str, bool], int] | None = None  # the latest tool call and how often it came
            for ev in [*turn.events, None]:
                ev = safe_event(ev) if ev is not None else None  # logs hold untrusted text too
                if isinstance(ev, ToolRequest):
                    t = self._past_call(ev, turn.approvals.get(ev.id))
                    if last is not None and last[0] == t:
                        last = (t, last[1] + 1)
                        continue
                elif isinstance(ev, (ToolResult, Usage, ApprovalNeeded, QuestionAsked)):
                    continue  # not shown here
                else:
                    t = None
                if last is not None:
                    (name, what, denied), times = last
                    rows = self._call_rows(name, what, f"  ×{times}" if times > 1 else "", dim=True)
                    if denied:
                        rows[-1].append("  denied", style="red")
                    for row in rows:
                        self.console.print(row, soft_wrap=True)
                last = (t, 1) if t is not None else None
                if isinstance(ev, TextEv):
                    self.text(ev.text)
                elif isinstance(ev, MessageRead):
                    self.user_message(ev.text)
                elif isinstance(ev, Error):
                    self.error(ev)
                elif isinstance(ev, Done) and ev.reason != "completed":
                    self.done(ev)
            if end := getattr(turn, "ended", None):
                self.goal_ended(end)
        self.console.rule(Text("the end of it" if reading else "now", style="dim"), align="left", style="dim")

    def goal_ended(self, end: dict[str, Any]) -> None:
        """How twinloop said a goal ended, as its log has it: the agent's last words above aren't that."""
        rounds, tokens = end.get("rounds") or 0, end.get("tokens") or 0
        facts = [f"{rounds} round{'s' * (rounds != 1)}"] + [f"{tokens:,} new tokens"] * bool(tokens)
        self.line()
        if end.get("reached"):
            self.line(f"✓ goal reached: the check passed · {' · '.join(facts)}", "bold green")
        else:
            why = " ".join(clean(str(end.get("why") or "no reason in the log")).split())
            self.line(f"■ goal not reached: {cut(why, 500)} · {' · '.join(facts)}", "bold yellow")

    @staticmethod
    def _past_call(ev: ToolRequest, ok: bool | None) -> tuple[str, str, bool]:
        return ev.name, summarize_input(ev.name, ev.input, 120), ok is False

    # -- models ------------------------------------------------------------------

    def table(self, rows: list[tuple[str, str]]) -> None:
        self.flush()
        t = Table(box=None, show_header=False, pad_edge=False)
        t.add_column(style="bold")
        t.add_column()
        for k, v in rows:
            t.add_row(Text(clean(k)), Text(clean(v)))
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
        self.console.print(table, soft_wrap=False)
        self.dim(":model <name> to switch (applies to the next task) · Tab completes names")


class _Activity:
    """Re-rendered on every refresh, so the timer, counts and streaming text
    stay current."""

    def __init__(self, r: "Renderer"):
        self.r = r

    def __rich__(self):
        # Only the tail fits on screen; the full reply is printed when done.
        size = self.r.console.size
        return Group(*(Text.assemble(*((text, look.for_rich(kind) if kind == "queued" else LIVE_STYLE.get(kind, "")) for kind, text in row))
                       for row in self.r.live_rows(size.width, max(6, size.height - 2))))


def _fit(s: str, width: int) -> str:
    """One line, cut to the width (wide characters count double)."""
    from rich.cells import cell_len, set_cell_size

    s = s.expandtabs(1).replace("\n", " ")
    return s if cell_len(s) <= width else set_cell_size(s, max(0, width - 1)) + "…"


def _filled(s: str, width: int) -> str:
    """One line, exactly as wide as the screen."""
    from rich.cells import cell_len

    s = _fit(s, width)
    return s + " " * (width - cell_len(s))


def tokens(n: int) -> str:
    if n < 1000:
        return str(n)
    if n < 100_000:
        return f"{n / 1000:.1f}k"
    return f"{round(n / 1000)}k"


def context_percent(u: Usage) -> int | None:
    if u.context_tokens is None or not u.context_window:
        return None
    return min(100, round(100 * u.context_tokens / u.context_window))


def _elapsed(secs: int) -> str:
    return f"{secs}s" if secs < 60 else f"{secs // 60}m{secs % 60:02d}s"


def keep_line_breaks(md: str) -> str:
    """Markdown joins consecutive lines into one paragraph; models mean them
    as separate lines (poems, short lists without bullets, addresses). Turn
    single newlines into hard breaks, except inside fenced code and tables."""
    out: list[str] = []
    fence = False
    lines = md.split("\n")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            fence = not fence
            out.append(line)
            continue
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        soft = (not fence and stripped and nxt and not stripped.startswith("|") and not nxt.startswith("|")
                and not nxt.startswith(("```", "~~~")) and not line.endswith("  "))
        out.append(line + "  " if soft else line)
    return "\n".join(out)


# -- terminal safety -----------------------------------------------------------------
# Engine and tool text is untrusted: a command's output could carry escape
# sequences that clear the screen, fake an approval box or write the
# clipboard (OSC 52). Every control character except newline and tab is shown
# as a visible escape instead, so what you see is what will run.

_CONTROL = {c: f"\\x{c:02x}" for c in [*range(0x00, 0x20), 0x7f, *range(0x80, 0xa0)] if c not in (0x09, 0x0a)}
# Unicode tricks that reorder or hide text: direction marks and overrides,
# zero-width and blank characters, line separators, invisible "tag" letters.
_CONTROL.update({c: f"\\u{c:04x}" if c < 0x10000 else f"\\U{c:08x}" for c in [
    0xad, 0x61c, 0x115f, 0x1160, 0x17b4, 0x17b5, 0x180e, *range(0x200b, 0x2010), *range(0x2028, 0x202f),
    *range(0x2060, 0x2070), 0x3164, 0xfeff, 0xffa0, *range(0xfff9, 0xfffc), *range(0xe0000, 0xe0080),
    *range(0xe0100, 0xe01f0)]})


def clean(s: str) -> str:
    return s.translate(_CONTROL) if isinstance(s, str) else s


def cut(line: str, limit: int) -> str:
    """One line of something you're asked to trust: says so when it's cut."""
    line = clean(line)
    return line if len(line) <= limit else f"{line[:limit]} … ({len(line) - limit} more characters)"


def has_control(s: Any) -> bool:
    if isinstance(s, str):
        return clean(s) != s
    if isinstance(s, dict):
        return any(has_control(v) for v in s.values())
    if isinstance(s, (list, tuple)):
        return any(has_control(v) for v in s)
    return False


def clean_value(v: Any) -> Any:
    if isinstance(v, str):
        return clean(v)
    if isinstance(v, dict):
        return {clean(k) if isinstance(k, str) else k: clean_value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [clean_value(x) for x in v]
    if isinstance(v, tuple):  # (level, note) and (path, change) pairs
        return tuple(clean_value(x) for x in v)
    return v


def safe_event(ev: Any) -> Any:
    """A copy of the event that is safe to print."""
    import dataclasses

    changes = {}
    for f in dataclasses.fields(ev):
        if f.name.startswith("_"):
            continue
        val = getattr(ev, f.name)
        if isinstance(val, (str, dict, list)):
            changes[f.name] = clean_value(val)
    return dataclasses.replace(ev, **changes) if changes else ev
