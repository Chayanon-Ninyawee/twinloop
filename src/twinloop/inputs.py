"""Line input. Two implementations behind one tiny interface:

- PromptInput: interactive terminal (prompt_toolkit) with persistent history,
  line editing, Alt+Enter for newlines, Tab completion and a status bar.
- PlainInput: anything else (pipes, files, tests). Ctrl+C arrives as SIGINT.

read() returns the line, None on EOF, or INTERRUPT when the user pressed
Ctrl+C inside the prompt (raw mode: no SIGINT is sent).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path
from typing import Literal, Protocol, TextIO

Kind = Literal["task", "approval"]
INTERRUPT = object()

COMMANDS = {
    "/model": "show or switch model",
    "/new": "start a fresh conversation",
    "/help": "list commands",
    "/exit": "quit",
}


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


class PromptInput:  # pragma: no cover - needs a real terminal
    def __init__(
        self,
        *,
        model_names: Callable[[], Iterable[str]],
        toolbar: Callable[[], str],
        history_file: Path | None = None,
    ):
        from prompt_toolkit import PromptSession
        from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
        from prompt_toolkit.completion import Completer, Completion
        from prompt_toolkit.history import FileHistory, InMemoryHistory
        from prompt_toolkit.key_binding import KeyBindings

        class SlashCompleter(Completer):
            def get_completions(self, document, complete_event):
                text = document.text_before_cursor
                if not text.startswith("/"):
                    return
                if text.startswith("/model "):
                    arg = text[len("/model "):]
                    for name in model_names():
                        if name.startswith(arg):
                            yield Completion(name, start_position=-len(arg))
                    return
                if " " in text:
                    return
                for cmd, meta in COMMANDS.items():
                    if cmd.startswith(text):
                        yield Completion(cmd, start_position=-len(text), display_meta=meta)

        kb = KeyBindings()

        @kb.add("escape", "enter")  # Alt+Enter / Esc Enter: newline
        def _(event):
            event.current_buffer.insert_text("\n")

        path = history_file or history_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._toolbar = toolbar
        self.tasks = PromptSession(
            history=FileHistory(str(path)),
            auto_suggest=AutoSuggestFromHistory(),
            completer=SlashCompleter(),
            complete_while_typing=True,
            key_bindings=kb,
            enable_history_search=False,
        )
        self.approvals = PromptSession(history=InMemoryHistory())

    async def read(self, prompt: str, kind: Kind) -> str | None | object:
        from prompt_toolkit.formatted_text import FormattedText

        try:
            if kind == "approval":
                return await self.approvals.prompt_async(FormattedText([("bold ansiyellow", prompt)]))
            return await self.tasks.prompt_async(
                FormattedText([("bold ansicyan", prompt)]),
                bottom_toolbar=lambda: FormattedText([("", " " + self._toolbar() + " ")]),
                prompt_continuation=lambda width, line_number, wrap_count: "… ".rjust(width),
            )
        except KeyboardInterrupt:
            return INTERRUPT
        except EOFError:
            return None
