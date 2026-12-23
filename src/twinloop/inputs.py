"""Line input. Two implementations behind one tiny interface:

- PromptInput: interactive terminal (prompt_toolkit), vim-style: Enter is a
  newline, Ctrl+S or :w sends, Esc goes to normal mode, and `:` there opens a
  command line under the box. Persistent history, Tab completion of commands.
- PlainInput: anything else (pipes, files, tests). Ctrl+C arrives as SIGINT.

read() returns the text, a Cmd (a command from the command line), None on
EOF, or INTERRUPT when the user pressed Ctrl+C inside the prompt (raw mode: no
SIGINT is sent). PlainInput only returns text; commands there are lines that
start with ":".
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TextIO

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.lexers import Lexer

Kind = Literal["task", "approval", "approval_medium", "approval_high", "reason"]

# Approval answers. In a terminal they are single keys (no Enter needed),
# except that a high-risk action needs the word "yes".
APPROVAL_KEYS = {"y": "once", "a": "session", "s": "sandbox", "n": "deny", "e": "explain", "v": "view"}
APPROVAL_WORDS = {"yes": "once", "always": "session", "sandbox": "sandbox", "no": "deny", "": "deny"}
# Keys pressed this soon after the prompt appears are ignored: a keypress
# meant for something else must not answer a medium/high-risk approval.
ARM_DELAY = {"approval": 0.0, "approval_medium": 0.6, "approval_high": 1.2}


def parse_approval(text: str | None, high: bool = False) -> str:
    """'once' | 'session' | 'sandbox' | 'deny' | 'explain' | 'view', or
    'need_yes' when a high-risk action got a bare y/a. Anything else unclear
    is 'deny'."""
    if text is None:
        return "deny"
    t = text.strip().lower()
    if high:
        if t == "yes":
            return "once"
        if t in ("y", "a", "always", "ye"):
            return "need_yes"
    return APPROVAL_KEYS.get(t) or APPROVAL_WORDS.get(t) or "deny"
INTERRUPT = object()


@dataclass(frozen=True)
class Cmd:
    """A command entered on the vim-style command line, e.g. ":model sonnet"."""

    text: str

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


ALIASES = {f"{PREFIX}{a}": f"{PREFIX}exit" for a in ("quit", "q", "q!", "qa", "qa!", "quit!")}
_COMMAND_WORD = re.compile(re.escape(PREFIX) + r"[A-Za-z][\w-]*!?(?=\s|$)")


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
    commands_in_text = True  # no separate command line: ":model x" lines are commands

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
    # mode badge on the status line
    "mode.insert": "bold ansicyan",
    "mode.normal": "bold #af87ff",
    "mode.visual": "bold ansigreen",
    "mode.replace": "bold ansired",
    "mode.command": "bold ansiyellow",
    "auto-suggestion": "#6c6c6c",
}

HINTS = {
    "insert": "Ctrl+S send · Esc normal mode",
    "normal": f":w send · {PREFIX} command · i insert",
    "command": "Enter run · Tab complete · Esc cancel",
}
SEND_COMMANDS = (f"{PREFIX}w", f"{PREFIX}send", f"{PREFIX}wq", f"{PREFIX}x")


class PromptInput:  # pragma: no cover - needs a real terminal
    commands_in_text = False  # commands come from the command line, as Cmd
    """Vim-style task box.

    - Insert mode (the start): type; Enter is a newline. Ctrl+S sends.
    - Esc: normal mode, with vim motions (h j k l w b 0 $ dd x u ...).
      Enter there only moves to the next line, never sends.
    - `:` in normal mode opens a command line under the box, separate from
      the text: `:w` sends, `:q` quits, `:model`, `:new`, ... run commands
      and keep your unsent text for the next prompt.
    """

    def __init__(
        self,
        *,
        model_names: Callable[[], Iterable[tuple[str, str]]],  # (name, description)
        toolbar: Callable[[], str],
        history_file: Path | None = None,
    ):
        from prompt_toolkit import PromptSession
        from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
        from prompt_toolkit.buffer import Buffer
        from prompt_toolkit.enums import EditingMode
        from prompt_toolkit.filters import Condition, has_focus, vi_insert_mode, vi_navigation_mode
        from prompt_toolkit.history import FileHistory, InMemoryHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.key_binding.vi_state import InputMode
        from prompt_toolkit.layout import ConditionalContainer, Window
        from prompt_toolkit.layout.controls import BufferControl
        from prompt_toolkit.styles import Style

        _round_frame_corners()
        path = history_file or history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._toolbar = toolbar
        self._draft = ""            # unsent text kept across a command
        self._message = ""          # one-off note shown on the status line
        self._cmd_active = False

        self.cmd = Buffer(
            completer=SlashCompleter(model_names),
            complete_while_typing=True,
            history=FileHistory(str(path.with_name("command-history"))),
            multiline=False,
        )
        self._cmd_window = Window(BufferControl(self.cmd, lexer=CommandLexer()), height=1,
                                  dont_extend_height=True)

        kb = KeyBindings()
        in_cmd = has_focus(self.cmd)
        in_task = ~in_cmd

        @kb.add("c-s", filter=in_task, eager=True)
        def _(event):
            self._send(event.app)

        @kb.add("enter", filter=in_task & vi_insert_mode, eager=True)
        def _(event):
            event.current_buffer.newline(copy_margin=False)

        @kb.add("enter", filter=in_task & vi_navigation_mode, eager=True)
        def _(event):  # vim: Enter = start of next line; it never sends
            b = event.current_buffer
            b.cursor_down(count=event.arg)
            b.cursor_position += b.document.get_start_of_line_position(after_whitespace=True)

        @kb.add("escape", "enter", filter=in_task, eager=True)
        def _(event):  # a fast Esc then Enter must not send either
            event.app.vi_state.input_mode = InputMode.NAVIGATION

        @kb.add(":", filter=in_task & vi_navigation_mode, eager=True)
        def _(event):
            self._open_cmd(event.app)

        @kb.add("enter", filter=in_cmd, eager=True)
        def _(event):
            self._run_cmd(event.app)

        @kb.add("escape", filter=in_cmd, eager=True)
        @kb.add("c-c", filter=in_cmd, eager=True)
        def _(event):
            self._close_cmd(event.app)

        @kb.add("backspace", filter=in_cmd & Condition(lambda: self.cmd.text == PREFIX), eager=True)
        def _(event):  # vim: backspace over the ":" leaves the command line
            self._close_cmd(event.app)

        style = Style.from_dict(STYLE)
        # reserve_space_for_menu=0: otherwise the framed box grows to fill the
        # rows prompt_toolkit keeps free for the completion menu.
        common = dict(style=style, erase_when_done=True, include_default_pygments_style=False,
                      reserve_space_for_menu=0)
        self.tasks = PromptSession(
            history=FileHistory(str(path)),
            auto_suggest=AutoSuggestFromHistory(),
            multiline=True,
            editing_mode=EditingMode.VI,
            key_bindings=kb,
            enable_history_search=False,
            **common,
        )
        # Esc must switch modes at once, not wait for a possible Alt+key.
        self.tasks.app.ttimeoutlen = 0.05
        self.tasks.app.timeoutlen = 0.4

        import time as _time

        from prompt_toolkit.keys import Keys

        self._approval_kind = "approval"
        self._armed_at = 0.0
        armed = Condition(lambda: _time.monotonic() >= self._armed_at)
        high = Condition(lambda: self._approval_kind == "approval_high")
        empty = Condition(lambda: not self.approvals.default_buffer.text)

        akb = KeyBindings()

        @akb.add(Keys.Any, filter=~armed, eager=True)
        @akb.add("enter", filter=~armed, eager=True)
        def _(event):  # too soon after the prompt appeared: ignore
            pass

        for key in APPROVAL_KEYS:
            # One keypress answers. For a high-risk action, y and a just type
            # (the answer is the word "yes" + Enter); the others still answer,
            # but only as the first key, so typing "yes" works.
            only = armed & empty & (~high if key in ("y", "a") else Condition(lambda: True))

            @akb.add(key, filter=only)
            def _(event, key=key):
                event.current_buffer.text = key
                event.current_buffer.validate_and_handle()

        self.approvals = PromptSession(history=InMemoryHistory(), key_bindings=akb, **common)
        self.reasons = PromptSession(history=InMemoryHistory(), **common)

        # Under the task box: the command line while it's open, else the status.
        container = self.tasks.layout.container
        container.children.insert(1, ConditionalContainer(self._cmd_window,
                                                          filter=Condition(lambda: self._cmd_active)))
        self._add_status_line(self.tasks)
        self._completions_below_box(self.tasks)
        for session in (self.tasks, self.approvals, self.reasons):
            self._fit_to_content(session)

    # -- command line -------------------------------------------------------------

    def _open_cmd(self, app) -> None:
        from prompt_toolkit.key_binding.vi_state import InputMode

        self._message = ""
        self.cmd.reset()
        self.cmd.insert_text(PREFIX)
        self._cmd_active = True
        app.layout.focus(self._cmd_window)
        app.vi_state.input_mode = InputMode.INSERT

    def _close_cmd(self, app) -> None:
        from prompt_toolkit.key_binding.vi_state import InputMode

        self._cmd_active = False
        self.cmd.reset()
        app.layout.focus(self.tasks.default_buffer)
        app.vi_state.input_mode = InputMode.NAVIGATION

    def _run_cmd(self, app) -> None:
        text = self.cmd.text.strip()
        if text and text != PREFIX:
            self.cmd.append_to_history()
        self._close_cmd(app)
        if not text or text == PREFIX:
            return
        if text in SEND_COMMANDS:
            self._send(app)
            return
        # Any other command: return it, and keep the unsent text for later.
        self._draft = self.tasks.default_buffer.text
        app.exit(result=Cmd(text))

    def _send(self, app) -> None:
        buf = self.tasks.default_buffer
        if not buf.text.strip():
            self._message = "nothing to send"
            return
        buf.validate_and_handle()  # saves history, ends the prompt with the text

    # -- layout helpers -------------------------------------------------------------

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
        # after the command line, so the list hangs under what's being typed
        session.layout.container.children.insert(2, ConditionalContainer(
            VSplit([Window(width=1), menu]),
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
        from prompt_toolkit.filters import Condition, is_done
        from prompt_toolkit.layout import ConditionalContainer, Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        status = ConditionalContainer(
            Window(FormattedTextControl(self._status), height=1, style="class:status"),
            filter=~is_done & Condition(lambda: not self._cmd_active),
        )
        session.layout.container.children.insert(2, status)

    def _mode(self) -> str:
        from prompt_toolkit.application import get_app_or_none
        from prompt_toolkit.key_binding.vi_state import InputMode

        app = get_app_or_none()
        if self._cmd_active:
            return "command"
        if app is None:
            return "insert"
        if self.tasks.default_buffer.selection_state is not None:
            return "visual"
        mode = app.vi_state.input_mode
        if mode is InputMode.NAVIGATION:
            return "normal"
        if mode is InputMode.REPLACE:
            return "replace"
        return "insert"

    def _status(self):
        """Status line under the box: mode and info on the left, key hints on
        the right."""
        from prompt_toolkit.application import get_app_or_none
        from prompt_toolkit.formatted_text import FormattedText

        mode = self._mode()
        badge = f" {mode.upper()} "
        info = "  " + (self._message or self._toolbar())
        hints = HINTS.get(mode, HINTS["normal"])
        app = get_app_or_none()
        width = app.output.get_size().columns if app else 80
        room = width - len(badge) - len(hints) - 4
        if len(info) > room:  # keep the key hints visible; shorten the info instead
            info = info[: max(0, room - 1)] + "…"
        gap = width - len(badge) - len(info) - len(hints) - 2
        return FormattedText([(f"class:mode.{mode}", badge), ("", info), ("", " " * max(1, gap)),
                              ("class:status.hint", hints)])

    @staticmethod
    def _echo(prompt_style: str, prompt: str, text: str) -> None:
        """After the box is erased, leave a compact copy of what was entered."""
        from prompt_toolkit import print_formatted_text
        from prompt_toolkit.formatted_text import FormattedText

        lines = text.split("\n") or [""]
        parts = [(prompt_style, prompt), ("class:echo.text", lines[0])]
        for extra in lines[1:]:
            parts += [("", "\n" + " " * len(prompt)), ("class:echo.text", extra)]
        print_formatted_text(FormattedText(parts), style=_style())

    @staticmethod
    def _echo_cmd(text: str) -> None:
        from prompt_toolkit import print_formatted_text
        from prompt_toolkit.formatted_text import FormattedText

        cmd = known_command(text)
        parts = [("class:command", cmd), ("class:echo.text", text[len(cmd):])] if cmd else [("class:echo.text", text)]
        print_formatted_text(FormattedText(parts), style=_style())

    async def read(self, prompt: str, kind: Kind) -> str | Cmd | None | object:
        from prompt_toolkit.formatted_text import FormattedText

        try:
            if kind in ARM_DELAY:
                import time as _time

                self._approval_kind = kind
                self._armed_at = _time.monotonic() + ARM_DELAY[kind]
                high = kind == "approval_high"
                answer = await self.approvals.prompt_async(
                    FormattedText([("bold ansired" if high else "bold ansiyellow", " " + prompt)]),
                    placeholder=FormattedText([("class:placeholder", "yes + Enter")] if high else []),
                    style=_style(approval=True, high=high),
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
            draft, self._draft = self._draft, ""
            self._cmd_active = False
            result = await self.tasks.prompt_async(
                FormattedText([("class:prompt", " ❯ ")]),
                default=draft,
                placeholder=FormattedText([("class:placeholder", "Type a task · Ctrl+S sends · Esc then : for commands")]),
                show_frame=True,  # prompt_async defaults this to False, not None
                prompt_continuation=lambda width, line_number, wrap_count: "   ",
            )
            self._message = ""
            if isinstance(result, Cmd):
                self._echo_cmd(result.text)
                return result
            if result.strip():
                self._echo("class:echo", "❯ ", result)
            return result
        except KeyboardInterrupt:
            self._cmd_active = False
            return INTERRUPT
        except EOFError:
            return None


def _style(approval: bool = False, high: bool = False):
    from prompt_toolkit.styles import Style

    d = dict(STYLE)
    if approval:
        d["frame.border"] = "ansired" if high else "ansiyellow"
    return Style.from_dict(d)
