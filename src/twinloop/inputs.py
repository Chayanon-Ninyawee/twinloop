"""Line input. Two implementations behind one tiny interface:

- PromptInput: interactive terminal (prompt_toolkit), vim-style: Enter is a
  newline, Ctrl+S or :w sends, Esc goes to normal mode, and `:` there opens a
  command line under the box. Persistent history, Tab completion of commands.
  `@` offers the project's files (mentions.py).
- PlainInput: anything else (pipes, files, tests). Ctrl+C arrives as SIGINT.

read() returns the text, a Cmd (a command from the command line), a Drop (you
dragged files in, and have to be asked about them), None on EOF, or INTERRUPT when the user pressed Ctrl+C inside the prompt (raw mode: no
SIGINT is sent). PlainInput only returns text; commands there are lines that
start with ":".
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TextIO

from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.lexers import Lexer

from twinloop import drop, look
from twinloop.drop import Drop
from twinloop.folds import Folds
from twinloop.mentions import FileCompleter, Files
from twinloop.runs import Runs
from twinloop.tail import Tail, drawn
from twinloop.viewer import Screen, tab_names

# "busy": the task box while a task runs (only inputs with busy_box = True).
# "question": your answer to a question of the agent's (questions.py).
# "drop": one key of drop_keys, after Tab (dropping.py).
Kind = Literal["task", "busy", "approval", "reason", "question", "drop"]

# Approval answers: single keys in a terminal (no Enter needed).
APPROVAL_KEYS = {"y": "once", "a": "session", "t": "site", "s": "sandbox", "n": "deny", "e": "explain", "v": "view", "w": "web"}
APPROVAL_WORDS = {"yes": "once", "always": "session", "sandbox": "sandbox", "no": "deny", "": "deny"}


def parse_approval(text: str | None) -> str:
    """'once' | 'session' | 'site' | 'sandbox' | 'deny' | 'explain' | 'view' | 'web'.
    Anything unclear is 'deny'."""
    if text is None:
        return "deny"
    t = text.strip().lower()
    return APPROVAL_KEYS.get(t) or APPROVAL_WORDS.get(t) or "deny"
INTERRUPT = object()
_VIEW = object()  # Ctrl+O: the box makes room for the viewer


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
    f"{PREFIX}search": "find earlier conversations of this project: <words> · then read <n> or continue <n>",
    f"{PREFIX}btw": "a side question while the agent works: <question>, answered from the record of the conversation, without tools; the agent isn't told · new <question>: in a fresh side conversation",
    f"{PREFIX}drop": "files and pictures you dragged in, or pasted with Ctrl+V: nothing shows them · <file or folder> · remove [n|all] · stop (waiting for an upload)",
    f"{PREFIX}compact": "save to memory, then compact the context",
    f"{PREFIX}handoff": "write the work in progress to memory (for Claude Code or a later session)",
    f"{PREFIX}access": "what the agent can reach, what asks you, what never happens",
    f"{PREFIX}config": "your editor on twinloop's settings (folders, programs, commands, sites, MCP servers, VM images, rules): for this project, yours alone · shared (the project's file, for everyone) · user (all your projects)",
    f"{PREFIX}mcp": "what the MCP servers in the box offer now, and why one can't be used",
    f"{PREFIX}approvals": "what asked for your approval before, and your answers (all: more)",
    f"{PREFIX}usage": "where the tokens and the time went, from twinloop's logs: this conversation, the latest goals, the last days (all: every goal and day)",
    f"{PREFIX}waiting": "changes that wait for your yes before they reach the project",
    f"{PREFIX}goal": "work until a check passes: <what you want>: the agent reads the project, asks you what is open and proposes the goal with a check · with a last line check: <command> (and freeze: <files>, show: <a command whose output the end shows>) it is taken as written, and waits its turn if something is before it · nothing shows the list · continue [n] [your answer] · also <more> · out [n] · drop [n] · aside · move <n> <to> · remove <n>",
    f"{PREFIX}away": "deny what needs approval at once and list it for later (off: you're back)",
    f"{PREFIX}notify": "mails to you while you're away: nothing shows what is set · test (sends one now)",
    f"{PREFIX}trust": "review and trust changed CLAUDE.md / AGENTS.md / memory / skills of the project",
    f"{PREFIX}run": "run <command> yourself, in the box (Ctrl+C stops it) · run! also gives its output to the agent",
    f"{PREFIX}show": "unfold long output (Ctrl+O) · <n> prints the nth latest here",
    f"{PREFIX}todo": "the agent's task list for longer work: what is done, what it works on, what is left",
    f"{PREFIX}skill": "start a skill: <name> [what to do] · new (look at what the agent proposes) · suggest (commands it ran in several tasks) · nothing lists them",
    f"{PREFIX}diff": "what the last task changed",
    f"{PREFIX}review": "look for bugs in your uncommitted changes · <commit or branch>: in everything since then · fix <n ...|all>",
    f"{PREFIX}undo": "undo what the last task changed (again: one further back)",
    f"{PREFIX}rewind": "back to before one of your messages: the conversation, the files or both · all · <n> [conversation|files|both] · undo",
    f"{PREFIX}memory": "memory: show · review · undo · edit [page] · trust",
    f"{PREFIX}remember": "remember <text> (-u: about you, all projects)",
    f"{PREFIX}forget": "forget <text>: find matching notes, d deletes",
    f"{PREFIX}help": "list commands",
    f"{PREFIX}restart": "end twinloop and start it again in this conversation, with the same options (after you reinstalled it); installs nothing",
    f"{PREFIX}exit": "quit",
}


ALIASES = {f"{PREFIX}{a}": f"{PREFIX}exit" for a in ("quit", "q", "q!", "qa", "qa!", "quit!")}
ALIASES[f"{PREFIX}perms"] = f"{PREFIX}access"  # its old name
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


# What can follow a command, for the list while you type: the words before the
# one being typed, then each word that fits there and what it does. Only a help
# for typing: the commands themselves decide what a word means.
SUBCOMMANDS: dict[str, dict[str, str]] = {
    f"{PREFIX}search": {"read": "<n>: read a result", "continue": "<n>: go on with that conversation"},
    f"{PREFIX}btw": {"new": "<question>: in a fresh side conversation"},
    f"{PREFIX}drop": {"remove": "[n|all]", "stop": "stop waiting for an upload"},
    f"{PREFIX}drop remove": {"all": ""},
    f"{PREFIX}approvals": {"all": "more of them"},
    f"{PREFIX}usage": {"all": "every goal and day there are logs for"},
    f"{PREFIX}goal": {
        "continue": "[your answer]: go on with the stopped goal, then with those that wait · <n> [your answer]: with work that was set aside",
        "also": "<more>: add to the goal",
        "out": "take the stopped goal's work out as it is · <n>: work that was set aside",
        "drop": "throw the stopped goal's work away · <n>: work that was set aside",
        "aside": "set the stopped goal's work aside, so the next goal can start",
        "move": "<n> <to>: another place in the list",
        "remove": "<n>: take a goal that waits off the list",
    },
    f"{PREFIX}away": {"off": "you're back: approvals ask again, and what was denied is listed"},
    f"{PREFIX}notify": {"test": "send a mail now"},
    f"{PREFIX}skill": {"new": "look at what the agent proposes", "suggest": "commands the agent ran in several tasks, which could become a skill"},
    f"{PREFIX}review": {"fix": "<n ...|all>: have findings fixed"},
    f"{PREFIX}review fix": {"all": ""},
    f"{PREFIX}rewind": {"all": "every message", "undo": "take the last rewind back"},
    f"{PREFIX}memory": {"show": "", "review": "", "undo": "", "edit": "[page]", "trust": ""},
    f"{PREFIX}config": {"shared": "the project's file, for everyone", "user": "for all your projects"},
    f"{PREFIX}remember": {"-u": "about you, for all projects"},
}


class SlashCompleter(Completer):
    """Completes command names while the first word is being typed, then the
    words a command knows (`SUBCOMMANDS`), and model names after `:model `.
    Nothing for ordinary text, even if it mentions a command."""

    def __init__(self, model_names: Callable[[], Iterable[tuple[str, str]]]):
        self.model_names = model_names

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if not text.startswith(PREFIX) or "\n" in text:
            return
        if re.fullmatch(re.escape(PREFIX) + r"[\w-]*", text):
            for cmd, meta in COMMANDS.items():
                if cmd.startswith(text):
                    yield Completion(cmd, start_position=-len(text), display_meta=meta)
            return
        if (cmd := known_command(text)) is None:
            return
        *before, word = re.split(r"[ \t]", text)  # the last one is being typed, and may be empty
        if "" in before:
            return  # two spaces: free text, not our words
        if ALIASES.get(cmd, cmd) == f"{PREFIX}model":
            found = self.model_names() if len(before) == 1 else ()
        else:
            found = SUBCOMMANDS.get(" ".join([ALIASES.get(cmd, cmd), *before[1:]]), {}).items()
        for name, meta in found:
            if name.startswith(word):
                yield Completion(name, start_position=-len(word), display_meta=meta)


GOAL_START = re.compile(re.escape(PREFIX) + r"goal(?=\s|$)")  # at the start of a line: a pasted command can hold several goals
GOAL_LINE = re.compile(r"[ \t]*(check|freeze|show):", re.IGNORECASE)


def goal_starts(text: str) -> int:
    """How many goals a command holds, as the command line counts them while you type. `:goal` decides for itself (goalqueue.blocks)."""
    if not GOAL_START.match(text):
        return 0
    return sum(1 for line in text.split("\n") if GOAL_START.match(line))


EACH_HAS_ITS_CHECK = " goals, as written, each with its own check"  # the end of goalqueue.will() for several goals that are all complete


def goal_hint(text: str) -> str:
    """While you type a `:goal` command: what sending it will lead to
    (goalqueue.will). Only a hint: nothing starts or is decided by it."""
    if not (m := GOAL_START.match(text)):
        return ""
    from twinloop.goalqueue import will

    return will(text[m.end():], short=True)


class CommandLexer(Lexer):
    """Highlight the command word, but only when the input is a command. In a
    `:goal` of several lines also where each goal begins, and its `check:` and
    `freeze:` lines: that is how `:goal` will read it."""

    def lex_document(self, document):
        lines = document.lines
        cmd = known_command(document.text)
        goals = bool(GOAL_START.match(document.text))

        def get_line(i):
            line = lines[i]
            if i == 0 and cmd:
                return [("class:command", cmd), ("", line[len(cmd):])]
            if goals and (m := GOAL_START.match(line)):
                return [("class:command", m[0]), ("", line[m.end():])]
            if goals and (m := GOAL_LINE.match(line)):
                return [("class:command.part", m[0]), ("", line[m.end():])]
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
    busy_box = False         # lines are read one at a time: nothing is read while a task runs
    drop_keys: tuple[str, ...] = ()

    def __init__(self, readline: Callable[[], Awaitable[str | None]], out: TextIO | None = None):
        self._readline = readline
        self.out = out or sys.stdout

    async def read(self, prompt: str, kind: Kind) -> str | None | object:
        self.out.write(prompt)
        self.out.flush()
        line = await self._readline()
        return None if line is None else line.rstrip("\n")


def _spaced(before: str, text: str, after: str) -> str:
    """A path in the middle of your text stays a word of its own."""
    return (" " if before and not before[-1].isspace() and before[-1] not in "([{<\"'`" else "") + text + ("" if after[:1].isspace() else " ")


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
    "attached": "ansicyan",
    # status line under the box: plain grey text, no reverse-video bar
    "status": "#8a8a8a",
    # completion list under the box
    "completion-menu": "bg:default",
    "completion-menu.completion": "bg:default #875fff",  # the default text is black: unreadable on a dark terminal
    "completion-menu.meta.completion": "bg:default #6c6c6c",
    "scrollbar.background": "bg:default",
    "scrollbar.button": "bg:#5f5f5f",
    "status.hint": "#6c6c6c",
    # echo of what was entered (a message is printed by render.user_message)
    "echo": "bold ansicyan",
    "echo.text": "",
    "command": "bold #af87ff",
    "command.part": "#af87ff",
    # mode badge on the status line
    "mode.insert": "bold ansicyan",
    "mode.normal": "bold #af87ff",
    "mode.visual": "bold ansigreen",
    "mode.replace": "bold ansired",
    "mode.command": "bold ansiyellow",
    "auto-suggestion": "#6c6c6c",
    # what the agent is doing, above the box while a task runs (render.LIVE_STYLE)
    "live.thinking": "#8a8a8a italic",
    "live.activity": "ansicyan",
    "live.detail": "#8a8a8a",
    "live.toolname": "ansicyan bold",
    "live.tool": "ansicyan",
    "live.count": "bold",
    "live.error": "ansired",
    "status.waiting": "bold ansiyellow",
    "status.asked": "bold ansimagenta",
    # Ctrl+O (viewer.py)
    "view.title": "ansicyan",
    "view.error": "ansired",
    "tab": "#8a8a8a",
    "view.agent": "bold",
    "view.selected": "bold",
    "view.about": "",
    "view.rule": "#8a8a8a",
}

HINTS = {
    "insert": "Ctrl+S send · Esc normal mode",
    "normal": f":w send · {PREFIX} command · i insert",
    "command": "Enter run · Ctrl+J new line · Tab complete · Esc cancel",
}
GOAL_COMMAND = "Enter run · Ctrl+J new line · Esc cancel"  # while the line says what a :goal command will do, and is too long for all keys
LONG_COMMAND = "Enter run · Ctrl+J new line · PgUp PgDn · Esc cancel"  # it has more lines than fit
BUSY_HINTS = {
    "insert": "Ctrl+S queue message · Ctrl+C cancel task",
    "normal": f":w queue message · {PREFIX} command · i insert",
    "command": HINTS["command"],
}
CHOOSING = "Tab or ↓ choose · Enter keep it"  # the list of files is open
MENU_ROWS = 8
CMD_ROWS = 12        # of the command line, before it scrolls: at least, on a screen that has them
CMD_LEAVES = 10      # rows of the screen the command line leaves to the box above it, the status line and the output
WATCH = "  Ctrl+O to watch"
TYPING_PAUSE = 2.0   # an approval doesn't take the keyboard this soon after a key in the task box
DROP_WAIT = 0.15     # some terminals send several dropped files one by one
TAB_FIRST = 4.0      # so long the question about a drop says that a key needs Tab before it
UNLOCKED = 10.0      # Tab at a question about a drop counts for so long
EXIT_AGAIN = 3.0     # a second Ctrl+C this soon after the first exits, when something in the box isn't sent yet
STRAY_KEYS = 0.3     # keys this soon after it did were meant for the box: ignored, too short to notice
EXIT_HINT = "not sent yet · Ctrl+C again exits without it · any other key goes on"
SEND_COMMANDS = (f"{PREFIX}w", f"{PREFIX}send", f"{PREFIX}wq", f"{PREFIX}x")


class PromptInput:
    """Vim-style task box.

    - Insert mode (the start): type; Enter is a newline. Ctrl+S sends.
    - Esc: normal mode, with vim motions (h j k l w b 0 $ dd x u ...).
      Enter there only moves to the next line, never sends.
    - `:` in normal mode opens a command line under the box, separate from
      the text: `:w` sends, `:q` quits, `:model`, `:new`, ... run commands
      and keep your unsent text for the next prompt.

    The same box stays open while a task runs (read(kind="busy")), with
    `live` rows above it and output printed over both (print_above). When an
    approval comes, the UI asks composing(): typed text must never answer it,
    so while you're typing it sets `waiting` and only Tab (`answer_now`)
    hands over the keyboard. Unsent text survives all of this.

    Ctrl+C with nothing to lose ends the prompt (INTERRUPT). With unsent
    text, attached files or a message that waits, the first one only says
    so on the status line, and a second within EXIT_AGAIN ends it; any other
    key starts over. While a task runs it always ends the prompt at once:
    there it cancels the task.

    `@` lists the project's files under the box, with none selected: Enter
    stays a newline until you choose one, and then only closes the list.

    Ctrl+O shows the folded outputs (viewer.py) in place of the box. What is
    printed meanwhile waits in _late until that screen closes.
    """

    commands_in_text = False  # commands come from the command line, as Cmd
    busy_box = True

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
        from prompt_toolkit.filters import Condition, has_focus, is_done, vi_insert_mode, vi_navigation_mode
        from prompt_toolkit.history import FileHistory, InMemoryHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.key_binding.vi_state import InputMode
        from prompt_toolkit.keys import Keys
        from prompt_toolkit.layout import ConditionalContainer, Window
        from prompt_toolkit.layout.dimension import Dimension
        from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl

        _round_frame_corners()
        path = history_file or history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._toolbar = toolbar
        self._draft = Document()    # unsent text kept across a command or an approval
        self._draft_mode = None     # vim mode it was left in (None: insert)
        self._draft_cmd = ""        # half-typed command line
        self._message = ""          # one-off note shown on the status line
        self._cmd_active = False
        self._busy = False          # a task runs while this box is open
        self._last_key = 0.0
        self._exit_until = 0.0      # Ctrl+C was pressed with something unsent: until then the next one exits
        self._exit_asked = False    # by the key that is being handled now
        self.unsent: Callable[[], bool] = lambda: False  # more that would be lost (set by the UI): messages that wait
        self._stray_until = 0.0
        self.live: Callable[[int, int], list] | None = None  # (width, height) -> render.LiveRow list
        self.waiting = False        # an approval waits for Tab
        self.asked = False          # what waits is a question of the agent's, not an approval
        self.choices = 0            # how many choices that has
        self.answer_now = False     # Tab was pressed
        self.folds: Folds | None = None  # what Ctrl+O shows
        self.show_message: Callable[[str], None] | None = None  # prints what you sent
        self.on_drop: Callable[[list[str]], str | None] | None = None  # files were dropped: the text for them, or None (you have to be asked)
        self.notes_above: Callable[[], list[tuple[str, str]]] = list  # more such lines: (text, hint)
        self.drop_keys: tuple[str, ...] = ()  # the answers to the question about a drop
        self._drop: Drop | None = None    # not handed over yet
        self._drop_timer: asyncio.TimerHandle | None = None
        self._unlocked_until = 0.0  # Tab was pressed at such a question
        self.tail: Tail | None = None  # the last rows of output on the screen (set by the UI); None: not known
        self._lifted = 0  # so many of them are under the box now: it moved up to make room for the list
        # Below 0: the box is so many rows lower than the output ends, to stay in the last rows of the screen.
        self._reached = False  # the box has been in the last row of the screen: from then on it stays there
        self._asked: deque[tuple[int, int, int]] = deque()  # for each question where the cursor is: (tail.forgotten, tail.count, _lifted) then
        self._rows = 0  # how high the screen was when the terminal last said where the box is
        self._needs = 0  # rows from where the output ends to the end of the box as it is drawn now; 0: it isn't drawn
        self._tab_first_until = 0.0  # a key came without it: the question says so for a moment
        self.before_view: Callable[[], None] = lambda: None
        self.runs = Runs()         # its other tabs; while one works, a line under the box says so
        self._viewer: Screen | None = None  # until you go back from it, also while it has to close for a moment
        self._view_open = False
        self._late: list[Callable[[], None]] = []
        self._at_files = FileCompleter(lambda: self.tasks.app.output.get_size().columns - 6)

        self.cmd = Buffer(
            completer=SlashCompleter(model_names),
            complete_while_typing=True,
            history=FileHistory(str(path.with_name("command-history"))),
            multiline=Condition(lambda: "\n" in self.cmd.text),  # then ↑↓ move in it; else they are its history
        )
        # As tall as its lines: a goal ends with a line `check:` (Ctrl+J, or a paste).
        # Several pasted goals are long: then it takes most of the screen, and scrolls with the cursor.
        self._cmd_window = Window(BufferControl(self.cmd, lexer=CommandLexer()), height=lambda: Dimension(min=1, max=self._cmd_rows()),
                                  dont_extend_height=True, wrap_lines=True)

        kb = KeyBindings()
        in_cmd = has_focus(self.cmd)
        in_task = ~in_cmd

        @kb.add("c-s", filter=in_task, eager=True)
        def _(event):
            self._send(event.app)

        @kb.add("enter", filter=in_task & vi_insert_mode, eager=True)
        def _(event):
            state = event.current_buffer.complete_state
            if state is not None and state.current_completion is not None:
                event.current_buffer.complete_state = None  # the path is in the text already
                return
            event.current_buffer.newline(copy_margin=False)

        @kb.add("@", filter=in_task & vi_insert_mode)
        def _(event):
            self._at_files.typed_at(event.current_buffer.document.text_before_cursor)
            event.current_buffer.insert_text("@")

        @kb.add("c-v", filter=in_task & vi_insert_mode, eager=True)
        def _(event):  # a picture in the clipboard becomes a file (dropping.py): the key is yours, so nothing is asked
            self._exit(Drop(clipboard=True))

        @kb.add(Keys.BracketedPaste, filter=in_task)
        def _(event):  # as prompt_toolkit does it, but an "@" in it isn't one you typed
            self._at_files.done()
            text = event.data.replace("\r\n", "\n").replace("\r", "\n")
            if self.on_drop is not None and (paths := drop.parse(text, drop.server() is not None)):
                said = self.on_drop(paths) if self._drop is None else None
                if said is None:
                    self._collect(Drop(tuple(paths), text))
                    return
                doc = event.current_buffer.document
                text = _spaced(doc.text_before_cursor, said, doc.text_after_cursor)
            event.current_buffer.insert_text(text)

        @kb.add("backspace", filter=in_task & vi_insert_mode & Condition(
            lambda: self._at_files.mention(self.tasks.default_buffer.document.text_before_cursor) is not None))
        def _(event):  # the list follows a correction too
            b = event.current_buffer
            b.delete_before_cursor(count=event.arg)
            if self._at_files.mention(b.document.text_before_cursor) is not None:
                b.start_completion()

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

        @kb.add("c-j", filter=in_cmd, eager=True)
        def _(event):  # Enter runs it, so a new line has a key of its own
            self.cmd.complete_state = None
            self.cmd.newline(copy_margin=False)

        @kb.add(Keys.BracketedPaste, filter=in_cmd)
        def _(event):  # a pasted command brings its own ":" (and its own lines: several goals at once)
            text = event.data.replace("\r\n", "\n").replace("\r", "\n")
            if self.cmd.text == PREFIX and text.lstrip().startswith(PREFIX):
                self.cmd.text = ""
                text = text.lstrip()
            self.cmd.complete_state = None
            self.cmd.insert_text(text.rstrip("\n"))

        @kb.add("pageup", filter=in_cmd, eager=True)
        def _(event):
            self.cmd.cursor_up(count=max(1, self._cmd_rows() - 2))

        @kb.add("pagedown", filter=in_cmd, eager=True)
        def _(event):
            self.cmd.cursor_down(count=max(1, self._cmd_rows() - 2))

        @kb.add("escape", filter=in_cmd, eager=True)
        @kb.add("c-c", filter=in_cmd, eager=True)
        def _(event):
            self._close_cmd(event.app)

        @kb.add("c-c", filter=in_task & Condition(lambda: not self._busy and time.monotonic() >= self._exit_until and self.has_unsent()), eager=True)
        def _(event):  # the first one, with something to lose: only say how to exit. Else prompt_toolkit's own ends the prompt
            self._exit_until = time.monotonic() + EXIT_AGAIN
            self._exit_asked = True
            asyncio.get_running_loop().call_later(EXIT_AGAIN + 0.05, event.app.invalidate)  # the line goes away by itself

        @kb.add("backspace", filter=in_cmd & Condition(lambda: self.cmd.text == PREFIX), eager=True)
        def _(event):  # vim: backspace over the ":" leaves the command line
            self._close_cmd(event.app)

        @kb.add("c-o", eager=True)
        def _(event):
            self._open_view(event.app)

        @kb.add("tab", filter=Condition(lambda: self.waiting), eager=True)
        def _(event):
            self.answer_now = True

        style = _style()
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
            completer=self._at_files,
            complete_while_typing=True,
            **common,
        )
        # Esc must switch modes at once, not wait for a possible Alt+key.
        self.tasks.app.ttimeoutlen = 0.05
        self.tasks.app.timeoutlen = 0.4
        self.tasks.app.key_processor.before_key_press += self._key_pressed
        self.tasks.app.key_processor.after_key_press += self._key_done
        self.tasks.app.before_render += self._before_render
        self.tasks.app.after_render += self._after_render
        renderer = self.tasks.app.renderer
        told, ask = renderer.report_absolute_cursor_row, renderer.request_absolute_cursor_position

        def asking() -> None:  # the answer comes later: remember what it is about
            waiting = len(renderer._waiting_for_cpr_futures)
            ask()
            if len(renderer._waiting_for_cpr_futures) > waiting and self.tail is not None:
                self._asked.append((self.tail.forgotten, self.tail.count, self._lifted))

        def where(row: int) -> None:  # the terminal's answer: where the box began when it was asked
            while len(self._asked) > max(1, len(renderer._waiting_for_cpr_futures)):
                self._asked.popleft()  # prompt_toolkit gave up waiting for those
            if self.tail is None or not self._asked:
                told(row)
                return
            forgotten, count, lifted = self._asked.popleft()
            # The renderer takes the answer for where the box begins now, and draws down to the last row from there.
            told(max(1, row + lifted - self._lifted))
            self._rows = self.tasks.app.output.get_size().rows
            if forgotten == self.tail.forgotten:  # else rows were written since that can't be counted
                self.tail.seen_at(self._rows - row + 1 - lifted - (self.tail.count - count))
                self._scrolled()  # the box was drawn since

        renderer.request_absolute_cursor_position = asking  # type: ignore[method-assign]
        renderer.report_absolute_cursor_row = where  # type: ignore[method-assign]

        @kb.add("c-l", eager=True)
        def _(event):  # the screen is emptied: no row above the box is what it was
            if self.tail is not None:
                self.tail.forget()
            self._lifted, self._reached = 0, False
            event.app.renderer.clear()

        akb = KeyBindings()
        for key in APPROVAL_KEYS:
            # One keypress answers; Enter on an empty box denies.
            @akb.add(key)
            def _(event, key=key):
                if time.monotonic() < self._stray_until:
                    return
                event.current_buffer.text = key
                event.current_buffer.validate_and_handle()

        self.approvals = PromptSession(history=InMemoryHistory(), key_bindings=akb, **common)
        self.reasons = PromptSession(history=InMemoryHistory(), **common)

        qkb = KeyBindings()
        for n in range(1, 10):
            # One key picks a choice, unless you're writing your own answer.
            @qkb.add(str(n), filter=Condition(lambda n=n: n <= self.choices and not self.questions.default_buffer.text), eager=True)
            def _(event, n=n):
                if time.monotonic() >= self._stray_until:
                    event.current_buffer.text = str(n)
                    event.current_buffer.validate_and_handle()

        @qkb.add("enter", filter=Condition(lambda: time.monotonic() < self._stray_until), eager=True)
        def _(event):
            pass

        self.questions = PromptSession(history=InMemoryHistory(), key_bindings=qkb, **common)

        dkb = KeyBindings()

        @dkb.add(Keys.Any, eager=True)
        def _(event):
            key, now = event.data, time.monotonic()
            if key in self.drop_keys and now < self._unlocked_until:
                event.app.exit(result=key)
            elif now >= self._stray_until:  # else it looks as if nothing worked; saying so answers nothing
                self._tab_first_until = now + TAB_FIRST
            self._unlocked_until = 0.0  # whatever else you type: Tab again

        for key in (Keys.BracketedPaste, "enter", "escape"):
            @dkb.add(key, eager=True)
            def _(event):
                self._unlocked_until = 0.0

        @dkb.add("tab", eager=True)
        def _(event):
            if (now := time.monotonic()) >= self._stray_until:
                self._unlocked_until = now + UNLOCKED
                self._tab_first_until = 0.0

        @dkb.add("c-c", eager=True)
        @dkb.add("c-d", eager=True)
        def _(event):
            event.app.exit(result="")

        @dkb.add(Keys.CPRResponse, eager=True)
        def _(event):  # Keys.Any would take the terminal's answer too
            row, _, _ = event.data[2:-1].partition(";")
            event.app.renderer.report_absolute_cursor_row(int(row))

        self.drops = PromptSession(history=InMemoryHistory(), key_bindings=dkb, **common)
        self.drops.app.key_processor.before_key_press += self._key_pressed

        # Under the task box: the command line while it's open, else the status.
        container = self.tasks.layout.container
        container.children.insert(1, ConditionalContainer(self._cmd_window,
                                                          filter=Condition(lambda: self._cmd_active)))
        container.children.insert(2, ConditionalContainer(
            Window(FormattedTextControl(lambda: [*tab_names(self.runs, only_active=True, width=self.tasks.app.output.get_size().columns - len(WATCH)), ("class:status.hint", WATCH)]), height=1),
            filter=~is_done & Condition(lambda: bool(self.runs.active))))
        self._add_status_line(self.tasks)
        self._completions_below_box(self.tasks)
        container.children.insert(0, ConditionalContainer(
            Window(FormattedTextControl(self._notes_text), dont_extend_height=True), filter=~is_done & Condition(lambda: bool(self.notes_above()))))
        container.children.insert(0, ConditionalContainer(  # last: the others count from the box
            Window(FormattedTextControl(self._live_text), dont_extend_height=True),
            filter=~is_done & Condition(lambda: self._busy)))
        for session in (self.tasks, self.approvals, self.reasons, self.questions, self.drops):
            self._fit_to_content(session)

    @property
    def files(self) -> Files | None:
        """What `@` offers (set by the UI). None: nothing."""
        return self._at_files.files

    @files.setter
    def files(self, files: Files | None) -> None:
        self._at_files.files = files

    # -- command line -------------------------------------------------------------

    def _cmd_rows(self) -> int:
        """How many rows the command line may take before it scrolls."""
        from prompt_toolkit.application import get_app_or_none

        app = get_app_or_none()
        rows = app.output.get_size().rows if app else 24
        return max(3, min(rows - 6, max(CMD_ROWS, rows - CMD_LEAVES)))

    def _cmd_place(self) -> str:
        """For the status line: where you are in a command of several lines, and how many goals it holds."""
        doc = self.cmd.document
        if doc.line_count < 2:
            return ""
        goals = goal_starts(doc.text)
        return f"line {doc.cursor_position_row + 1} of {doc.line_count}" + (f" · {goals} goals" if goals > 1 else "")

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
        if text == f"{PREFIX}show":
            self._open_view(app)
            return
        # Any other command: return it, and keep the unsent text for later.
        self._draft = self.tasks.default_buffer.document
        app.exit(result=Cmd(text))

    def _send(self, app) -> None:
        buf = self.tasks.default_buffer
        if self._drop is not None:  # you're asked about it first
            self._hand_over()
            return
        if not buf.text.strip():
            self._message = "write something to go with it" if self.notes_above() else "nothing to send"
            return
        self._at_files.done()
        buf.validate_and_handle()  # saves history, ends the prompt with the text

    # -- files you drag in (drop.py) ------------------------------------------------

    def _collect(self, new: Drop) -> None:
        old = self._drop or Drop()
        self._drop = Drop((*old.paths, *(p for p in new.paths if p not in old.paths)), old.text + new.text)
        if self._drop_timer is not None:
            self._drop_timer.cancel()
        self._drop_timer = asyncio.get_running_loop().call_later(DROP_WAIT, self._hand_over)

    def _hand_over(self) -> None:
        """The box closes, your text is kept, and you're asked about the drop.
        If it isn't open now, the next one hands it over."""
        if self._drop_timer is not None:
            self._drop_timer.cancel()
            self._drop_timer = None
        if self._drop is not None and self._exit(self._drop):
            self._drop = None

    def _exit(self, result: Drop | Cmd) -> bool:
        app = self.tasks.app
        if not app.is_running or app.future is None or app.future.done():
            return False
        self._keep_draft()
        app.exit(result=result)
        return True

    def bring(self, what: Drop) -> bool:
        """Hand this over now, unless you're typing: then False."""
        if self._cmd_active or self.waiting or self._drop is not None or time.monotonic() - self._last_key < TYPING_PAUSE:
            return False
        return self._exit(what)

    def again(self, what: Drop) -> None:
        """Its question had to go: the next box hands it over again."""
        if self._drop is None:
            self._drop = what

    def insert(self, text: str, spaced: bool = True) -> None:
        """Into the unsent text, where the cursor is."""
        d = self._draft
        if spaced:
            text = _spaced(d.text_before_cursor, text, d.text_after_cursor)
        self._draft = Document(d.text_before_cursor + text + d.text_after_cursor, d.cursor_position + len(text))

    def _drop_prompt(self, prompt: str):
        now = time.monotonic()
        if now < self._unlocked_until:
            return [("bold ansiyellow", " " + prompt.replace("Tab, then ", "now: "))]
        if now < self._tab_first_until and "Tab, then " in prompt:
            before, after = prompt.split("Tab, then ", 1)
            return [("bold ansiyellow", " " + before), ("bold reverse ansiyellow", " press Tab first "), ("bold ansiyellow", ", then " + after)]
        return [("bold ansiyellow", " " + prompt)]

    # -- Ctrl+O -------------------------------------------------------------------

    def _open_view(self, app) -> None:
        if self.folds is None:
            return
        self._keep_draft()
        app.exit(result=_VIEW)

    def view(self, screen: Screen) -> None:
        """Show this one in place of the next box, until you go back."""
        self._viewer = screen

    async def _view(self) -> bool:
        """The viewer, until you go back (True: with Ctrl+C). If it's
        cancelled, because the task ended or a question comes, the next box
        opens it again, unless you went to answer with Tab."""
        def tab() -> None:
            self.answer_now = True

        self._view_open, self.answer_now = True, False
        try:
            with self._own_session():
                stopped = await self._viewer.run(waiting=lambda: self.waiting, tab=tab, pressed=lambda: self._key_pressed(None), style=_style(),
                                                 input=self.tasks.app.input, output=self.tasks.app.output)
            self._viewer = None
            return stopped
        finally:
            self._view_open = False
            if self.answer_now:
                self._viewer = None
            late, self._late = self._late, []
            for put in late:
                put()

    # -- while a task runs ----------------------------------------------------------

    def _key_pressed(self, _processor) -> None:
        self._last_key = time.monotonic()

    def _key_done(self, _processor) -> None:
        """Any key but the Ctrl+C that asked starts over: the next Ctrl+C is the first again."""
        if not self._exit_asked:
            self._exit_until = 0.0
        self._exit_asked = False

    def has_unsent(self) -> bool:
        """Is there something a Ctrl+C at the prompt would lose?"""
        return bool(self.tasks.default_buffer.text.strip() or self._drop is not None or self.notes_above() or self.unsent())

    def composing(self) -> bool:
        """Is the user in the middle of typing? Then a single key could be
        part of a word, not an answer."""
        return bool(self._view_open or time.monotonic() < self._unlocked_until or self.tasks.default_buffer.text.strip() or self._cmd_active
                    or time.monotonic() - self._last_key < TYPING_PAUSE)

    def put_back(self, text: str) -> None:
        """Messages that weren't sent after all: into the box, before what's there."""
        rest = self._draft.text
        self._draft = Document(text + ("\n\n" + rest if rest.strip() else ""))

    def put_back_command(self, text: str) -> None:
        """A command that wasn't carried out, to correct: the command line opens with it."""
        self._draft_cmd = text

    def draft(self) -> str:
        """The unsent text, which stays: `:restart` won't lose it."""
        return self._draft.text

    def take_draft(self) -> str:
        """The unsent text, for `:goal` typed after it."""
        text, self._draft = self._draft.text.strip(), Document("")
        return text

    def print_above(self, put: Callable[[], None]) -> bool:
        """Run put(), which prints whole lines, with the open box out of the
        way. False if no box is open."""
        if self._view_open:
            self._late.append(put)
            return True
        app = next((s.app for s in (self.tasks, self.drops) if s.app.is_running), None)
        if app is None:
            return False
        app.renderer.erase()
        self._needs = 0
        self._back(app)
        put()
        app.invalidate()
        return True

    # -- room for the list, without scrolling (tail.py) ---------------------------------

    def _passing_rows(self, app, size) -> int:
        """The rows that are there only for a moment: the command line and the list."""
        state = app.current_buffer.complete_state
        rows = min(MENU_ROWS, len(state.completions)) if state is not None and state.completions else 0
        if self._cmd_active:
            rows += self._cmd_window.preferred_height(size.columns, size.rows).preferred
        return rows

    def _lift_wanted(self, app) -> int:
        """How many rows of output the box should cover, so that the command line and
        the list fit without the terminal scrolling. 0 whenever that isn't certainly right."""
        tail = self.tail
        size = app.output.get_size()
        if tail is None or app.is_done or self._view_open or size.columns != tail.width or not (rows := self._passing_rows(app, size)):
            return 0
        whole = app.layout.container.preferred_height(size.columns, size.rows).preferred
        room = max(whole - rows, tail.below or 0)  # from where the box begins to the last row of the screen
        missing = min(rows, whole - room)
        if missing <= 0 or whole > size.rows or tail.last(missing) is None:
            return 0
        return missing

    def _drop_wanted(self, app) -> int:
        """How many rows lower than the output ends the box should begin. Once it has
        been in the last row of the screen it stays there: when it gets shorter (the
        lines about what the agent is doing go away), the free rows are between the
        output and the box, where the next output goes, and not under the box for good."""
        tail = self.tail
        size = app.output.get_size()
        if tail is None or tail.below is None or not self._reached or app.is_done or self._view_open or size.columns != tail.width or size.rows != self._rows:
            return 0
        return max(0, tail.below - app.layout.container.preferred_height(size.columns, size.rows).preferred)

    def _after_render(self, app) -> None:
        """The terminal scrolled if the box needed more rows than there were."""
        if self.tail is None or app is not self.tasks.app or self._view_open:
            return
        size = app.output.get_size()
        self._needs = 0 if app.is_done else min(size.rows, app.layout.container.preferred_height(size.columns, size.rows).preferred) - self._lifted
        if size.rows == self._rows and size.columns == self.tail.width:
            self._scrolled()

    def _scrolled(self) -> None:
        tail = self.tail
        if tail is None or tail.below is None or not self._needs:
            return
        if self._needs >= tail.below:
            self._reached = True
            tail.below = min(self._needs, self._rows)

    def _back(self, app) -> None:
        """The cursor is where the moved box began: write the rows it covered again,
        or go up to where the output ends."""
        if self._lifted < 0:
            app.output.cursor_up(-self._lifted)
            app.output.flush()
            self._lifted = 0
        if not self._lifted:
            return
        rows, self._lifted = (self.tail.last(self._lifted) if self.tail is not None else None) or [], 0
        app.output.write_raw(drawn(rows))
        app.output.flush()

    def _before_render(self, app) -> None:
        if self.tail is None or app is not self.tasks.app:
            return
        size = app.output.get_size()
        if size.rows != self._rows:  # another height: where the box is isn't known until the terminal says
            self.tail.below = None
            if self._lifted < 0:
                app.renderer.erase()
                self._back(app)
        if self._lifted > 0 and size.columns != self.tail.width:
            app.renderer.erase()  # the terminal laid the screen out anew: put them back as well as that goes
            self._back(app)
            self.tail.forget()
            return
        want = self._lift_wanted(app) or -self._drop_wanted(app)
        if want == self._lifted:
            return
        app.renderer.erase()
        self._needs = 0
        self._back(app)
        if want > 0:
            app.output.cursor_up(want)
        elif want:
            app.output.cursor_down(-want)
        app.output.flush()
        self._lifted = want

    def _live_text(self):
        from prompt_toolkit.formatted_text import FormattedText

        if self.live is None:
            return FormattedText([])
        size = self.tasks.app.output.get_size()
        box = min(self.tasks.default_buffer.document.line_count, size.rows // 3)
        if (state := self.tasks.default_buffer.complete_state) is not None:
            box += min(MENU_ROWS, len(state.completions))
        parts: list[tuple[str, str]] = []
        for i, row in enumerate(self.live(size.columns, max(4, size.rows - box - 8 - bool(self.runs.active) - len(self.notes_above())))):
            parts += [("", "\n")] if i else []
            parts += [(f"class:live.{kind}" if kind else "", text) for kind, text in row]
        return FormattedText(parts)

    def _notes_text(self):
        from prompt_toolkit.utils import get_cwidth

        room, out = self.tasks.app.output.get_size().columns - 1, []
        for text, hint in self.notes_above():
            text, hint = " " + text, "  " + hint
            if get_cwidth(text + hint) > room:
                while text and get_cwidth(text + "…" + hint) > room:
                    text = text[:-1]
                text += "…"
            out += [("", "\n")] if out else []
            out += [("class:attached", text), ("class:status.hint", hint)]
        return out

    def _keep_draft(self) -> None:
        """The box closes without sending: keep everything as it was."""
        self._draft = self.tasks.default_buffer.document
        self._draft_mode = self.tasks.app.vi_state.input_mode
        self._draft_cmd = self.cmd.text if self._cmd_active else ""

    def _restore_draft(self, mode, cmd: str) -> None:
        app = self.tasks.app
        if cmd:
            self._open_cmd(app)
            self.cmd.insert_text(cmd[len(PREFIX):])
        elif mode is not None:
            app.vi_state.input_mode = mode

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

        menu = CompletionsMenu(max_height=MENU_ROWS, scroll_offset=1)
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
            filter=~is_done,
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

        if self.waiting and self.asked:
            return FormattedText([("class:status.asked", " ? the agent asks you something above · Tab to answer it (your text is kept)")])
        if self.waiting:
            return FormattedText([("class:status.waiting", " ▲ approval waiting above · Tab to answer it (your text is kept)")])
        if time.monotonic() < self._exit_until:
            return FormattedText([("class:status.waiting", " ▲ " + EXIT_HINT)])
        mode = self._mode()
        badge = f" {mode.upper()} "
        typing_at = mode == "insert" and self.files is not None and self._at_files.mention(self.tasks.default_buffer.document.text_before_cursor)
        place = self._cmd_place() if mode == "command" else ""
        goal = goal_hint(self.cmd.text) if mode == "command" else ""  # the task box sends tasks, never a command
        info = "  " + (self._message or " · ".join(x for x in (goal, place) if x) or (typing_at and self.files.problem) or self._toolbar())
        table = BUSY_HINTS if self._busy else HINTS
        hints = LONG_COMMAND if place and self.cmd.document.line_count > self._cmd_rows() else table.get(mode, table["normal"])
        if (state := self.tasks.default_buffer.complete_state) is not None and state.completions:
            hints = CHOOSING
        app = get_app_or_none()
        width = app.output.get_size().columns if app else 80
        if goal and mode == "command" and hints == table.get(mode) and len(info) > width - len(badge) - len(hints) - 4:
            hints = GOAL_COMMAND  # what sending will do matters more than the keys nobody needs for it
        room = width - len(badge) - len(hints) - 4
        if EACH_HAS_ITS_CHECK in goal and place and not self._message:  # all is well, and both count the goals: where you are matters in a long one
            info = "  " + (place if hints == LONG_COMMAND else goal)
        if len(info) > room:  # keep the key hints visible; shorten the info instead
            info = info[: max(0, room - 1)] + "…"
        gap = width - len(badge) - len(info) - len(hints) - 2
        return FormattedText([(f"class:mode.{mode}", badge), ("", info), ("", " " * max(1, gap)),
                              ("class:status.hint", hints)])

    def _print(self, parts: list[tuple[str, str]]) -> None:
        """A line of the input box's own, after the box is erased. The tail
        reads it like all other output."""
        import io

        from prompt_toolkit import print_formatted_text
        from prompt_toolkit.formatted_text import FormattedText
        from prompt_toolkit.output.vt100 import Vt100_Output

        if self.tail is None:
            print_formatted_text(FormattedText(parts), style=_style())
            return
        real, text = self.tasks.app.output, io.StringIO()
        try:
            size = real.get_size()
            print_formatted_text(FormattedText(parts), style=_style(), color_depth=real.get_default_color_depth(),
                                 output=Vt100_Output(text, lambda: size, term=os.environ.get("TERM")))
            real.write_raw(text.getvalue())
            real.flush()
            self.tail.feed(text.getvalue(), size.columns)
        except Exception:
            self.tail.forget()
            raise

    def _echo(self, prompt_style: str, prompt: str, text: str) -> None:
        """After the box is erased, leave a compact copy of what was entered."""
        lines = text.split("\n") or [""]
        parts = [(prompt_style, prompt), ("class:echo.text", lines[0])]
        for extra in lines[1:]:
            parts += [("", "\n" + " " * len(prompt)), ("class:echo.text", extra)]
        self._print(parts)

    def _echo_message(self, text: str) -> None:
        """After the box is erased, what you sent stays, as a block."""
        from twinloop.render import Renderer

        (self.show_message or Renderer().user_message)(text)

    def _echo_cmd(self, text: str) -> None:
        cmd = known_command(text)
        if (goals := goal_starts(text)) > 1:  # the list of what was understood follows, with each goal in it
            n = text.count("\n") + 1
            self._print([("class:command", cmd or ""), ("class:echo.text", f"  {goals} goals at once, {n} lines")])
            return
        self._print([("class:command", cmd), ("class:echo.text", text[len(cmd):])] if cmd else [("class:echo.text", text)])

    def _own_session(self):
        """For one prompt or the viewer: prompt_toolkit's slot for the running
        app, which get_app() reads. In a shared one, a prompt that ends while
        another runs empties it, and each redraw of the other then builds a
        DummyApplication (100% CPU). It counts for the calling task only, and
        a task waits for one prompt at a time."""
        from prompt_toolkit.application import create_app_session

        return create_app_session(input=self.tasks.app.input, output=self.tasks.app.output)

    async def _prompt(self, session, message, **options):
        with self._own_session():
            try:
                return await session.prompt_async(message, **options)
            finally:
                if self._lifted:  # it ended in a way that put nothing back: better late than never
                    self._back(session.app)

    async def read(self, prompt: str, kind: Kind) -> str | Cmd | Drop | None | object:
        from prompt_toolkit.formatted_text import FormattedText

        # handle_sigint=False everywhere: prompt_toolkit would otherwise
        # remove twinloop's own Ctrl+C handler (cli.py) when a prompt ends.
        try:
            if kind in ("approval", "question", "drop"):
                from prompt_toolkit.input.typeahead import clear_typeahead

                now = time.monotonic()
                if now - self._last_key < 60:  # the box was in use: drop keys meant for it
                    clear_typeahead(self.approvals.app.input)
                    self._stray_until = now + STRAY_KEYS
            if kind == "drop":
                self._unlocked_until = 0.0
                self._tab_first_until = 0.0
                try:
                    return await self._prompt(self.drops, lambda: self._drop_prompt(prompt), style=_style(approval=True), show_frame=True,
                                              handle_sigint=False, refresh_interval=0.5)
                finally:
                    self._unlocked_until = 0.0
            if kind == "question":
                return await self._prompt(
                    self.questions,
                    FormattedText([("bold ansimagenta", " " + prompt)]),
                    placeholder=FormattedText([("class:placeholder", "Enter alone: the agent decides")]),
                    style=_style(border="ansimagenta"),
                    show_frame=True,
                    handle_sigint=False,
                )
            if kind == "approval":
                answer = await self._prompt(
                    self.approvals,
                    FormattedText([("bold ansiyellow", " " + prompt)]),
                    style=_style(approval=True),
                    show_frame=True,  # prompt_async defaults this to False, not None
                    handle_sigint=False,
                )
                return answer
            if kind == "reason":
                answer = await self._prompt(
                    self.reasons,
                    FormattedText([("bold ansiyellow", " " + prompt)]),
                    placeholder=FormattedText([("class:placeholder", "tell the agent what to do instead")]),
                    style=_style(approval=True),
                    show_frame=True,
                    handle_sigint=False,
                )
                self._echo("bold ansiyellow", prompt, answer)
                return answer
            if self._viewer is not None and await self._view() and kind == "busy":
                return INTERRUPT  # without a task, Ctrl+C only leaves the viewer
            if self._drop is not None and self._drop_timer is None:
                got, self._drop = self._drop, None
                return got
            draft, mode, cmd = self._draft, self._draft_mode, self._draft_cmd
            self._draft, self._draft_mode, self._draft_cmd = Document(), None, ""
            self._cmd_active = False
            self._busy = kind == "busy"
            self._exit_until, self._exit_asked = 0.0, False
            hint = ("Type a message for the agent · it reads it without stopping" if self._busy
                    else "Type a task · Ctrl+S sends · Esc then : for commands")
            try:
                result = await self._prompt(
                    self.tasks,
                    FormattedText([("class:prompt", " ❯ ")]),
                    default=draft,
                    placeholder=FormattedText([("class:placeholder", hint)]),
                    show_frame=True,  # prompt_async defaults this to False, not None
                    prompt_continuation=lambda width, line_number, wrap_count: "   ",
                    refresh_interval=0.1 if self._busy else 1 if self.runs.active else 0,  # the live rows move
                    pre_run=lambda: self._restore_draft(mode, cmd),
                    handle_sigint=False,
                )
            except (asyncio.CancelledError, KeyboardInterrupt):
                self._keep_draft()
                raise
            finally:
                self._busy = False
            self._message = ""
            if result is _VIEW:
                self.before_view()
                self._viewer = Screen(self.folds, self.runs)
                return await self.read(prompt, kind)
            if isinstance(result, Drop):
                return result
            if kind == "busy" and not isinstance(result, Cmd):
                return result  # shown as queued, then printed once the agent reads it
            if isinstance(result, Cmd):
                self._echo_cmd(result.text)
                return result
            if result.strip():
                self._echo_message(result)
            return result
        except KeyboardInterrupt:
            self._cmd_active = False
            return INTERRUPT
        except EOFError:
            return None


def _style(approval: bool = False, high: bool = False, border: str = ""):
    from prompt_toolkit.styles import Style

    # Here and not in STYLE: they depend on NO_COLOR.
    here = look.for_prompt("selected")
    d = {**STYLE, "live.queued": look.for_prompt("queued"), "view.here": here, "tab.on": here,
         "completion-menu.completion.current": here, "completion-menu.meta.completion.current": here}
    if approval:
        d["frame.border"] = "ansired" if high else "ansiyellow"
    if border:
        d["frame.border"] = border
    return Style.from_dict(d)
