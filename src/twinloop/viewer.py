"""Ctrl+O: a screen of its own, with a tab for the folded outputs and one for
each run besides the main one (runs.py), to unfold and read.

It runs inside PromptInput.read(), in place of the box, so there is still
only one prompt that owns the keyboard. No key in here answers anything: when
an approval waits, it says so, and only Tab goes there.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from twinloop.folds import Fold, Folds
from twinloop.runs import Run, Runs

HINT = " ↑↓ move · Enter unfold/fold · n p next/previous · g G start/end · q back "
TABS = 3  # shown at once, besides main
TABS_HINT = " ←→ tab ·" + HINT


class Viewer:
    """One tab: what is unfolded and where you are. follow: stay at the end
    while more comes in, until you move; G goes back to that."""

    def __init__(self, folds: Folds, follow: bool = False):
        self.folds = folds
        self.follow = follow
        self.open: set[Fold] = set() if follow else set(folds.items[-1:])
        self._known: set[Fold] = set()
        self.at: tuple[Fold | None, int] = (folds.items[-1] if folds.items else None, 0)  # row 0: its title
        self.top = 0
        self._key: Any = None
        self._list: list[tuple[Fold, int]] = []
        self._start: dict[Fold, int] = {}
        self._fresh = True

    # -- where things are

    def layout(self, width: int) -> list[tuple[Fold, int]]:
        """Every line there is: (output, 0 for its title or its row from 1)."""
        items = self.folds.items
        if new := set(items) - self._known:
            self.open |= {f for f in new if f.expand}
            self._known = set(items)
        key = (width, tuple((id(f), f.version) for f in items), frozenset(map(id, self.open)))
        if key != self._key:
            self._key, self._list, self._start = key, [], {}
            self.open &= set(items)
            for f in items:
                self._start[f] = len(self._list)
                self._list += [(f, i) for i in range(1 + (len(f.rows(width - 4)) if f in self.open else 0))]
        return self._list

    def where(self, width: int) -> int:
        rows = self.layout(width)
        if self.follow and rows:
            self.at = rows[-1]
        fold, row = self.at
        if fold not in self._start:  # too old: dropped meanwhile
            return 0
        return min(self._start[fold] + row, len(rows) - 1)

    def move(self, to: int, width: int) -> None:
        if rows := self.layout(width):
            self.follow = False
            self.at = rows[max(0, min(to, len(rows) - 1))]

    def toggle(self) -> None:
        fold = self.at[0]
        if fold is not None:
            self.follow = False
            self.open ^= {fold}
            self.at = (fold, 0)

    def step(self, by: int) -> None:
        """To the next or previous output; back to the title of this one first."""
        items, (fold, row) = self.folds.items, self.at
        self.follow = False
        if fold in items:
            i = items.index(fold) + (0 if by < 0 and row else by)
            self.at = (items[max(0, min(i, len(items) - 1))], 0) if 0 <= i < len(items) else self.at

    def text(self, width: int, height: int) -> list[tuple[str, str]]:
        from twinloop.render import _fit

        rows = self.layout(width)
        if not rows:
            return [("class:status", "  nothing yet")]
        at = self.where(width)
        if self._fresh:
            self.top, self._fresh = at, False
        self.top = max(0, min(max(min(self.top, at), at - height + 1), len(rows) - height))
        out: list[tuple[str, str]] = []
        for i, (fold, row) in enumerate(rows[self.top:self.top + height], self.top):
            here = " class:view.here" if i == at else ""
            if row == 0:
                note = f"{fold.lines} line{'s' * (fold.lines != 1)}" if fold.note is None else fold.note
                count = f" · {note}" if note else ""
                title = _fit(f"{'▾' if fold in self.open else '▸'} {fold.title}", max(4, width - len(count) - 1))
                out += [("class:view.error" + here if fold.error else "class:view.title" + here, title), ("class:status" + here, count)]
            else:
                out += [("class:status" + here, "  │ "), (here.strip(), fold.rows(width - 4)[row - 1])]
            out.append(("", "\n"))
        return out[:-1]


def tab_names(runs: Runs, current: Run | None = None, only_active: bool = False) -> list[tuple[str, str]]:
    """main · reviewer 12 steps 1m20s, for the line under the box and the tabs."""
    from twinloop.render import SPINNER, _elapsed

    out = [("class:tab.on" if current is None else "class:tab", " main ")]
    every = (runs.active if only_active else runs.items)[::-1]  # the latest first
    first = max(0, min(every.index(current) - 1, len(every) - TABS)) if current in every else 0
    if first:
        out.append(("class:status.hint", f"│ {first} newer "))
    for run in every[first:first + TABS]:
        mark = SPINNER[int(time.monotonic() * 5) % len(SPINNER)] if not run.how else "✓" if run.how == "done" else "■"
        about = f" · {run.steps} step{'s' * (run.steps != 1)} · {_elapsed(run.seconds)}" if run is current or not run.how else ""
        out += [("class:status.hint", "│"), ("class:tab.on" if run is current else "class:tab", f" {mark} {run.name}{about} ")]
    if (rest := len(every) - first - TABS) > 0:
        out.append(("class:status.hint", f"│ {rest} earlier "))
    return out


class Screen:
    """The tabs. It's kept when the screen has to close for a moment: run()
    again goes on where you were. Starts with what is running, if anything."""

    def __init__(self, folds: Folds, runs: Runs):
        self.folds, self.runs = folds, runs
        self.current: Run | None = runs.active[-1] if runs.active else None  # None: the main run's outputs
        self._tabs: dict[Run | None, Viewer] = {}

    @property
    def tab(self) -> Viewer:
        if self.current not in self.runs.items:  # too old: dropped meanwhile
            self.current = None
        if self.current not in self._tabs:
            run = self.current
            self._tabs[run] = Viewer(self.folds) if run is None else Viewer(run.folds, follow=not run.how)
        return self._tabs[self.current]

    def switch(self, by: int) -> None:
        tabs = [None, *self.runs.items[::-1]]
        at = tabs.index(self.current) if self.current in tabs else 0
        self.current = tabs[max(0, min(at + by, len(tabs) - 1))]

    async def run(self, *, waiting: Callable[[], bool], tab: Callable[[], None], pressed: Callable[[], None], style: Any,
                  **app: Any) -> bool:
        """Until you go back. True: Ctrl+C."""
        from prompt_toolkit.application import Application
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.layout import ConditionalContainer, HSplit, Layout, Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        kb = KeyBindings()

        def size() -> tuple[int, int]:
            s = view.output.get_size()
            return s.columns, max(1, s.rows - 1 - bool(self.runs.items))

        def on(*keys: str) -> Callable[[Callable[[], None]], None]:
            def add(do: Callable[[], None]) -> None:
                for key in keys:
                    kb.add(key, eager=key != "escape")(lambda event: do())
            return add

        def go(by: int) -> None:
            self.tab.move(self.tab.where(size()[0]) + by, size()[0])

        def end() -> None:
            self.tab.move(len(self.tab.layout(size()[0])), size()[0])
            self.tab.follow = self.current is not None and not self.current.how

        on("up", "k")(lambda: go(-1))
        on("down", "j")(lambda: go(1))
        on("pageup", "c-b", "c-u")(lambda: go(1 - size()[1]))
        on("pagedown", "c-f", "c-d")(lambda: go(size()[1] - 1))
        on("g", "home")(lambda: self.tab.move(0, size()[0]))
        on("G", "end")(end)
        on("n")(lambda: self.tab.step(1))
        on("p")(lambda: self.tab.step(-1))
        on("enter", "space")(lambda: self.tab.toggle())
        on("right", "l")(lambda: self.switch(1))
        on("left", "h")(lambda: self.switch(-1))
        on("q", "c-o", "escape")(lambda: view.exit(result=False))
        on("c-c")(lambda: view.exit(result=True))
        on("tab")(lambda: tab() if waiting() else None)

        def status() -> list[tuple[str, str]]:
            return [("class:status.waiting", " ▲ your answer is needed · Tab goes there")] if waiting() else [
                ("class:status.hint", TABS_HINT if self.runs.items else HINT)]

        view: Application[bool] = Application(
            layout=Layout(HSplit([Window(FormattedTextControl(lambda: self.tab.text(*size()), focusable=True, show_cursor=False)),
                                  ConditionalContainer(Window(FormattedTextControl(lambda: tab_names(self.runs, self.current)), height=1),
                                                       filter=Condition(lambda: bool(self.runs.items))),
                                  Window(FormattedTextControl(status), height=1)])),
            key_bindings=kb, style=style, full_screen=True, refresh_interval=0.2, **app)
        view.ttimeoutlen = 0.05
        view.key_processor.before_key_press += lambda _: pressed()
        return await view.run_async(handle_sigint=False)
