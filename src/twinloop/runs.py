"""Runs besides the main one: the reviewer, a goal's draft, memory cleanup, sub-agents.

    engine -> events -> whoever started the run   (decides what they mean)
                    \\-> Run.event()               (what you see in its tab)

Only for watching: a Run is never asked anything and never answers, and
nothing reads what is in it but the screen (viewer.py). It's gone when
twinloop ends; the log has the events.
"""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from twinloop.events import Done, Error, Event, Text, TextDelta, ThinkingDelta, ToolRequest, ToolResult
from twinloop.folds import Fold, Folds

MOST = 10             # runs kept, counted from the latest
MOST_CHARS = 2_000_000  # of each
MOST_LIVE = 4_000     # characters of what is being written right now


class Run:
    def __init__(self, name: str):
        self.name = name
        self.folds = Folds(MOST_CHARS)
        self.steps = 0
        self.how = ""  # empty: still going
        self._started = time.monotonic()
        self._took = 0.0
        self._live: Fold | None = None  # what it is writing or thinking now
        self._calls: dict[str, Fold] = {}

    def __enter__(self) -> Run:
        return self

    def __exit__(self, *_: Any) -> None:
        self._took = time.monotonic() - self._started
        self.how = self.how or "stopped"
        self._live = None
        for call in self._calls.values():
            call.note = "stopped"

    @property
    def seconds(self) -> int:
        return int(self._took if self.how else time.monotonic() - self._started)

    def event(self, ev: Event) -> None:
        match ev:
            case TextDelta(text):
                self._write("writes", text)
            case ThinkingDelta(text):
                self._write("thinks", text)
            case Text(text):
                if self._live in self.folds.items and self._live.title == "writes":  # the whole of what was shown so far
                    self.folds.items.remove(self._live)
                self._live = None
                if text.strip():
                    self.folds.add("says", text, note="", expand=True)
            case ToolRequest():
                from twinloop.render import summarize_input

                self._live = None
                self.steps += 1
                self._calls[ev.id] = self.folds.add(f"{ev.name}  {summarize_input(ev.name, ev.input)}", "", note="running")
            case ToolResult():
                if (call := self._calls.pop(ev.id, None)) is not None:
                    call.note, call.error = None, ev.is_error
                    self.folds.set(call, ev.output)
            case Error():
                self.folds.add("error", ev.message, True, note="", expand=True)
            case Done():
                self.how = "done" if ev.reason == "completed" else ev.reason.replace("_", " ")
                if ev.detail:
                    self.folds.add(self.how, ev.detail, ev.reason == "error", note="", expand=True)

    def _write(self, what: str, piece: str) -> None:
        if not piece:
            return
        if self._live is None or self._live.title != what:
            self._live = self.folds.add(what, "", note="", expand=True)
        self.folds.set(self._live, (self._live.text + piece)[-MOST_LIVE:])


class Runs:
    def __init__(self) -> None:
        self.items: list[Run] = []  # the latest last
        self._count: Counter[str] = Counter()

    def start(self, name: str) -> Run:
        """Use it with `with`, so its end is always noticed."""
        self._count[name] += 1
        n = self._count[name]
        self.items.append(run := Run(name if n == 1 else f"{name} {n}"))
        over = max(0, len(self.items) - MOST)
        for old in [r for r in self.items if r.how][:over]:  # never one that still runs
            self.items.remove(old)
        return run

    @property
    def active(self) -> list[Run]:
        return [r for r in self.items if not r.how]
