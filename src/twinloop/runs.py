"""Runs besides the main one: a goal's reviewer, tester and draft, memory cleanup, sub-agents.

    engine -> events -> whoever started the run   (decides what they mean)
                    \\-> Run.event()               (what you see in its tab)

Runs.main is the main agent's own state, for the header there; what it did
is on the main screen.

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
from twinloop.policy_paths import shown

MOST = 10             # runs kept, counted from the latest
MOST_CHARS = 2_000_000  # of each
MOST_LIVE = 4_000     # characters of what is being written right now
MOST_TASK = 300       # characters of its task, for the header
IDLE = "idle"         # Run.how of the main agent before you send anything
EARLIER = "only to read"  # of an earlier conversation (search.py)
LIMITS = ("step limit", "max turns", "token limit", "took too long")  # Run.how when it ran out of what it may use
SUB_AGENT = "sub-agent"
_NOT_IN_A_TAB = str.maketrans({"│": "|", "[": "(", "]": ")", "‹": "<", "›": ">"})  # they'd look like the next tab, or the active one


def _brief(task: str) -> str:
    """In one line and safe to show: a model may have written it."""
    task = " ".join(task[:MOST_TASK * 4].split())
    return shown(task if len(task) <= MOST_TASK else task[:MOST_TASK] + "…")


class Run:
    def __init__(self, name: str, task: str = ""):
        self.name = name
        self.task = _brief(task)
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

    def again(self, task: str) -> None:
        """The main agent starts on something."""
        self.task, self.steps, self.how, self._started = _brief(task), 0, "", time.monotonic()

    def over(self, how: str = "") -> None:
        if not self.how:
            self._took, self.how = time.monotonic() - self._started, how or "stopped"

    @property
    def title(self) -> str:
        """Its name in the header."""
        return f"{SUB_AGENT} 1" if self.name == SUB_AGENT else self.name

    @property
    def label(self) -> str:
        """Its name on its tab: for a sub-agent what it does, with its number."""
        if self.task and self.title.startswith(SUB_AGENT):
            return f"{self.title.removeprefix(SUB_AGENT).strip()}: {self.task}".translate(_NOT_IN_A_TAB)
        return self.title

    @property
    def state(self) -> str:
        """In words: running, done, stopped or failed, and why."""
        if self.how in ("", "done", "stopped", EARLIER):
            return self.how or "running"
        if self.how in LIMITS:  # not a failure: it ran out of what it may use, and what it did until then stands
            return f"stopped: {self.how}"
        return {IDLE: "waiting for you", "cancelled": "stopped", "error": "failed"}.get(self.how, f"failed: {self.how}")

    @property
    def mark(self) -> str:
        from twinloop.render import SPINNER

        if not self.how:
            return SPINNER[int(time.monotonic() * 5) % len(SPINNER)]
        return "✓" if self.how == "done" else "✗" if self.state.startswith("failed") else "■"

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
                self.how = how_it_ended(ev)
                if ev.detail:
                    self.folds.add(self.how, ev.detail, ev.reason == "error", note="", expand=True)

    def _write(self, what: str, piece: str) -> None:
        if not piece:
            return
        if self._live is None or self._live.title != what:
            self._live = self.folds.add(what, "", note="", expand=True)
        self.folds.set(self._live, (self._live.text + piece)[-MOST_LIVE:])


def how_it_ended(ev: Done) -> str:
    return "done" if ev.reason == "completed" else ev.reason.replace("_", " ")


class Runs:
    def __init__(self) -> None:
        self.main = Run("main")
        self.main.how = IDLE
        self.items: list[Run] = []  # the latest last
        self._count: Counter[str] = Counter()

    def start(self, name: str, task: str = "") -> Run:
        """task: what it is for, in a few words. Use it with `with`, so its end is always noticed."""
        self._count[name] += 1
        n = self._count[name]
        self.items.append(run := Run(name if n == 1 else f"{name} {n}", task))
        over = max(0, len(self.items) - MOST)
        for old in [r for r in self.items if r.how][:over]:  # never one that still runs
            self.items.remove(old)
        return run

    @property
    def active(self) -> list[Run]:
        return [r for r in self.items if not r.how]
