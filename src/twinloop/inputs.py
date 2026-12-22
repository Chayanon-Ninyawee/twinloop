"""Line input. Two implementations behind one tiny interface:

- PromptInput: interactive terminal (prompt_toolkit) with persistent history,
  line editing, Shift+Enter for newlines, Tab completion and a status bar.
- PlainInput: anything else (pipes, files, tests). Ctrl+C arrives as SIGINT.

read() returns the line, None on EOF, or INTERRUPT when the user pressed
Ctrl+C inside the prompt (raw mode: no SIGINT is sent).
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Literal, Protocol, TextIO

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.lexers import Lexer

Kind = Literal["task", "approval", "reason"]

# Approval answers. In a terminal they are single keys (no Enter needed).
APPROVAL_KEYS = {"y": "once", "a": "session", "n": "deny", "e": "explain"}
APPROVAL_WORDS = {"yes": "once", "always": "session", "no": "deny", "": "deny"}


def parse_approval(text: str | None) -> str:
    """'once' | 'session' | 'deny' | 'explain'. Anything unclear is 'deny'."""
    if text is None:
        return "deny"
    t = text.strip().lower()
    return APPROVAL_KEYS.get(t) or APPROVAL_WORDS.get(t) or "deny"
INTERRUPT = object()

# Commands start with ":" (as in vim), not "/", so they can never be confused
# with paths: "/dev", "/tmp/x is full" etc. always go to the agent as tasks.
PREFIX = ":"

COMMANDS = {
    f"{PREFIX}model": "show or switch model",
    f"{PREFIX}new": "start a fresh conversation",
    f"{PREFIX}perms": "what twinloop may read, edit and run",
    f"{PREFIX}help": "list commands",
    f"{PREFIX}exit": "quit",
}


ALIASES = {f"{PREFIX}quit": f"{PREFIX}exit", f"{PREFIX}q": f"{PREFIX}exit"}
_COMMAND_WORD = re.compile(re.escape(PREFIX) + r"[A-Za-z][\w-]*(?=\s|$)")


def parse_command(text: str) -> tuple[str, str] | None:
    """(command, argument) if the input IS a command: it starts with a command
    word such as `:model sonnet`. Anything else is a task, including text that
    mentions a command later or starts with a path. Unknown command words like
    `:wat` are returned too, so the UI says "unknown command" instead of
    sending a typo to the model. `:)` is not a command word."""
    m = _COMMAND_WORD.match(text)
    if not m:
        return None
    return m.group(0), text[m.end():].strip()


def known_command(text: str) -> str | None:
    """The command at the start of `text`, if it is a real one."""
    parsed = parse_command(text)
    if parsed and (parsed[0] in COMMANDS or parsed[0] in ALIASES):
        return parsed[0]
    return None


class SlashCompleter(Completer):
    """Completes command names while the first word is being typed, and model
    names after `:model `. Nothing for ordinary text, even if it mentions a
    command."""

    def __init__(self, model_names: Callable[[], Iterable[tuple[str, str]]]):
        self.model_names = model_names

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith(PREFIX) or "\n" in text:
            return
        model_cmd = f"{PREFIX}model "
        if text.startswith(model_cmd) and known_command(text) == f"{PREFIX}model":
            arg = text[len(model_cmd):]
            if " " in arg:
                return
            for name, meta in self.model_names():
                if name.startswith(arg):
                    yield Completion(name, start_position=-len(arg), display_meta=meta)
            return
        if not re.fullmatch(re.escape(PREFIX) + r"[\w-]*", text):
            return
        for cmd, meta in COMMANDS.items():
            if cmd.startswith(text):
                yield Completion(cmd, start_position=-len(text), display_meta=meta)


class CommandLexer(Lexer):
    """Highlight the command word, but only when the input is a command."""

    def lex_document(self, document):
        lines = document.lines
        cmd = known_command(document.text)

        def get_line(i):
            line = lines[i]
            if i == 0 and cmd:
                return [("class:command", cmd), ("", line[len(cmd):])]
            return [("", line)]

        return get_line


class LineInput(Protocol):
    async def read(self, prompt: str, kind: Kind) -> str | None | object: ...


def history_path() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "twinloop" / "history"


def remember(line: str, history_file: Path | None = None) -> None:
    """Add a line typed outside the prompt (a command-line task) to the
    up-arrow history."""
    from prompt_toolkit.history import FileHistory

    path = history_file or history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    FileHistory(str(path)).append_string(line)


class PlainInput:
    def __init__(self, readline: Callable[[], Awaitable[str | None]], out: TextIO | None = None):
        self._readline = readline
        self.out = out or sys.stdout

    async def read(self, prompt: str, kind: Kind) -> str | None | object:
        self.out.write(prompt)
        self.out.flush()
        line = await self._readline()
        return None if line is None else line.rstrip("\n")


def _round_frame_corners() -> None:
    """prompt_toolkit draws square frames; use rounded corners instead."""
    from prompt_toolkit.widgets import base

    base.Border.TOP_LEFT, base.Border.TOP_RIGHT = "╭", "╮"
    base.Border.BOTTOM_LEFT, base.Border.BOTTOM_RIGHT = "╰", "╯"


STYLE = {
    # task box
    "frame.border": "#5f5f5f",
    "prompt": "bold ansicyan",
    "placeholder": "#6c6c6c italic",
    # status line under the box: plain grey text, no reverse-video bar
    "status": "#8a8a8a",
    # completion list under the box
    "completion-menu": "bg:default",
    "completion-menu.completion": "bg:default #bcbcbc",
    "completion-menu.completion.current": "bg:default bold ansicyan",
    "completion-menu.meta.completion": "bg:default #6c6c6c",
    "completion-menu.meta.completion.current": "bg:default #8a8a8a",
    "scrollbar.background": "bg:default",
    "scrollbar.button": "bg:#5f5f5f",
    "status.hint": "#6c6c6c",
    # echo of submitted input
    "echo": "bold ansicyan",
    "echo.text": "",
    "command": "bold #af87ff",
    "auto-suggestion": "#6c6c6c",
}

HINTS = f"Shift+Enter newline · {PREFIX} commands"

# Terminals only tell Shift+Enter apart from Enter when asked to. We ask for
# xterm's modifyOtherKeys (mode 1: only otherwise-ambiguous keys change, so
# Ctrl+C etc. stay as they are) and understand both report formats. Where the
# terminal can't do it, Alt+Enter, Ctrl+J and "\" + Enter still add a newline.
SHIFT_ENTER_SEQUENCES = ("\x1b[27;2;13~", "\x1b[13;2u")
ENABLE_EXTENDED_KEYS = "\x1b[>4;1m"
DISABLE_EXTENDED_KEYS = "\x1b[>4m"


def _map_shift_enter() -> None:
    """prompt_toolkit reads Shift+Enter as plain Enter; make it Esc+Enter,
    which our newline binding handles."""
    from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
    from prompt_toolkit.keys import Keys

    for seq in SHIFT_ENTER_SEQUENCES:
        ANSI_SEQUENCES[seq] = (Keys.Escape, Keys.ControlM)


def _newline_or_submit(buffer) -> bool:
    """Enter after a trailing backslash: replace it with a newline (works in
    every terminal). Returns True if it did."""
    doc = buffer.document
    if doc.is_cursor_at_the_end and doc.text.endswith("\\"):
        buffer.delete_before_cursor(1)
        buffer.insert_text("\n")
        return True
    return False


class PromptInput:  # pragma: no cover - needs a real terminal
    def __init__(
        self,
        *,
        model_names: Callable[[], Iterable[tuple[str, str]]],  # (name, description)
        toolbar: Callable[[], str],
        history_file: Path | None = None,
    ):
        from prompt_toolkit import PromptSession
        from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
        from prompt_toolkit.history import FileHistory, InMemoryHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.styles import Style

        _round_frame_corners()

        kb = KeyBindings()

        _map_shift_enter()

        @kb.add("escape", "enter")  # Shift+Enter (mapped above), Alt+Enter, Esc Enter
        @kb.add("c-j")
        def _(event):
            event.current_buffer.insert_text("\n")

        @kb.add("enter")
        def _(event):
            if not _newline_or_submit(event.current_buffer):
                event.current_buffer.validate_and_handle()

        path = history_file or history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._toolbar = toolbar
        style = Style.from_dict(STYLE)
        # reserve_space_for_menu=0: otherwise the framed box grows to fill the
        # rows prompt_toolkit keeps free for the completion menu.
        common = dict(style=style, erase_when_done=True, include_default_pygments_style=False,
                      reserve_space_for_menu=0)
        self.tasks = PromptSession(
            history=FileHistory(str(path)),
            auto_suggest=AutoSuggestFromHistory(),
            completer=SlashCompleter(model_names),
            lexer=CommandLexer(),
            complete_while_typing=True,
            key_bindings=kb,
            enable_history_search=False,
            **common,
        )
        akb = KeyBindings()
        for key in APPROVAL_KEYS:
            # One keypress answers; Enter on an empty box denies.
            @akb.add(key)
            def _(event, key=key):
                event.current_buffer.text = key
                event.current_buffer.validate_and_handle()

        self.approvals = PromptSession(history=InMemoryHistory(), key_bindings=akb, **common)
        self.reasons = PromptSession(history=InMemoryHistory(), **common)
        self._add_status_line(self.tasks)
        self._completions_below_box(self.tasks)
        for session in (self.tasks, self.approvals, self.reasons):
            self._fit_to_content(session)

    @staticmethod
    def _completions_below_box(session) -> None:
        """Show completions as a list under the box instead of a floating menu
        inside it (the box is only as tall as its text, so a float would be
        clipped away)."""
        from prompt_toolkit.layout import FloatContainer, walk
        from prompt_toolkit.layout.menus import CompletionsMenu, MultiColumnCompletionsMenu

        for c in walk(session.layout.container):
            if isinstance(c, FloatContainer):
                c.floats[:] = [f for f in c.floats
                               if not isinstance(f.content, (CompletionsMenu, MultiColumnCompletionsMenu))]
        from prompt_toolkit.filters import has_completions, to_filter
        from prompt_toolkit.layout import ConditionalContainer, VSplit, Window

        menu = CompletionsMenu(max_height=8, scroll_offset=1)
        menu.content.dont_extend_height = to_filter(True)  # only as tall as its entries
        session.layout.container.children.insert(1, ConditionalContainer(
            VSplit([Window(width=3), menu]),  # line up with the text inside the box
            filter=has_completions,
        ))

    @staticmethod
    def _fit_to_content(session) -> None:
        """The input window would otherwise stretch to fill the rest of the
        screen, making the framed box huge. Grow only with the text."""
        from prompt_toolkit.filters import to_filter

        session.layout.current_window.dont_extend_height = to_filter(True)

    def _add_status_line(self, session) -> None:
        """Put a one-line status directly under the input box. (prompt_toolkit's
        bottom_toolbar is pinned to the bottom of the terminal instead.)"""
        from prompt_toolkit.filters import is_done
        from prompt_toolkit.layout import ConditionalContainer, Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        status = ConditionalContainer(
            Window(FormattedTextControl(self._status), height=1, style="class:status"),
            filter=~is_done,
        )
        session.layout.container.children.insert(1, status)

    def _status(self):
        """Status line under the box: info on the left, key hints on the right."""
        from prompt_toolkit.application import get_app_or_none
        from prompt_toolkit.formatted_text import FormattedText

        left = "  " + self._toolbar()
        app = get_app_or_none()
        width = app.output.get_size().columns if app else 80
        room = width - len(HINTS) - 4
        if len(left) > room:  # keep the key hints visible; shorten the info instead
            left = left[: max(0, room - 1)] + "…"
        gap = width - len(left) - len(HINTS) - 2
        return FormattedText([("", left), ("", " " * gap), ("class:status.hint", HINTS)])

    @staticmethod
    def _echo(prompt_style: str, prompt: str, text: str) -> None:
        """After the box is erased, leave a compact copy of what was entered."""
        from prompt_toolkit import print_formatted_text
        from prompt_toolkit.formatted_text import FormattedText

        lines = text.split("\n") or [""]
        cmd = known_command(text)
        first = [("class:command", cmd), ("class:echo.text", lines[0][len(cmd):])] if cmd else [("class:echo.text", lines[0])]
        parts = [(prompt_style, prompt), *first]
        for extra in lines[1:]:
            parts += [("", "\n" + " " * len(prompt)), ("class:echo.text", extra)]
        print_formatted_text(FormattedText(parts), style=_style())

    async def read(self, prompt: str, kind: Kind) -> str | None | object:
        from prompt_toolkit.formatted_text import FormattedText

        try:
            if kind == "approval":
                answer = await self.approvals.prompt_async(
                    FormattedText([("bold ansiyellow", " " + prompt)]),
                    style=_style(approval=True),
                    show_frame=True,  # prompt_async defaults this to False, not None
                )
                return answer
            if kind == "reason":
                answer = await self.reasons.prompt_async(
                    FormattedText([("bold ansiyellow", " " + prompt)]),
                    placeholder=FormattedText([("class:placeholder", "tell the agent what to do instead")]),
                    style=_style(approval=True),
                    show_frame=True,
                )
                self._echo("bold ansiyellow", prompt, answer)
                return answer
            _term_write(ENABLE_EXTENDED_KEYS)  # only while we're reading a task
            try:
                text = await self.tasks.prompt_async(
                    FormattedText([("class:prompt", " ❯ ")]),
                    placeholder=FormattedText([("class:placeholder", f"Type a task, or {PREFIX} for commands")]),
                    show_frame=True,  # prompt_async defaults this to False, not None
                    prompt_continuation=lambda width, line_number, wrap_count: "   ",
                )
            finally:
                _term_write(DISABLE_EXTENDED_KEYS)
            if text.strip():
                self._echo("class:echo", "❯ ", text)
            return text
        except KeyboardInterrupt:
            return INTERRUPT
        except EOFError:
            return None


def _term_write(seq: str) -> None:
    try:
        sys.__stdout__.write(seq)
        sys.__stdout__.flush()
    except (OSError, ValueError, AttributeError):
        pass


def _style(approval: bool = False):
    from prompt_toolkit.styles import Style

    d = dict(STYLE)
    if approval:
        d["frame.border"] = "ansiyellow"
    return Style.from_dict(d)
