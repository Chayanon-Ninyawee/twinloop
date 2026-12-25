"""Ctrl+O: a screen of its own, with a tab for the folded outputs and one for
each run besides the main one (runs.py), to unfold and read. The top says
where you are: the tabs, which agent this is and what it does, and which of
its outputs is selected. That stays there while you scroll.

It runs inside PromptInput.read(), in place of the box, so there is still
only one prompt that owns the keyboard. No key in here answers anything: when
an approval waits, it says so, and only Tab goes there.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from twinloop.folds import Fold, Folds, wrapped
from twinloop.runs import EARLIER, IDLE, Run, Runs

HINT = " ↑↓ move · Enter unfold/fold · n p next/prev · g G start/end · q back "
TABS = 3  # shown at once, besides main
TABS_HINT = " ←→ tab ·" + HINT
MARK = "> "  # in front of the selected line


class Viewer:
    """One tab: what is unfolded and where you are. follow: stay at the end
    while more comes in, until you move; G goes back to that."""

    def __init__(self, folds: Folds, follow: bool = False):
        self.folds = folds
        self.follow = follow
        self.open: set[Fold] = set() if follow else set(folds.items[-1:])
        self._known: set[Fold] = set()
        self.at: tuple[Fold | None, int] = (folds.all[-1] if folds.all else None, 0)  # row 0: its title
        self.top = 0
        self.line: int | None = None  # which one of the lines drawn last is selected
        self._key: Any = None
        self._list: list[tuple[Fold, int]] = []
        self._start: dict[Fold, int] = {}
        self._fresh = True

    # -- where things are

    def layout(self, width: int) -> list[tuple[Fold, int]]:
        """Every line there is: (output, 0 for its title or its row from 1)."""
        items = self.folds.all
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
        items, (fold, row) = self.folds.all, self.at
        self.follow = False
        if fold in items:
            i = items.index(fold) + (0 if by < 0 and row else by)
            self.at = (items[max(0, min(i, len(items) - 1))], 0) if 0 <= i < len(items) else self.at

    def start_at(self, fold: Fold) -> None:
        """Before it's first shown: with this one at the top."""
        self.open.clear()  # those with expand open by themselves
        self.at, self._fresh = (fold, 0), True

    def to_pinned(self) -> None:
        """To the task list, unfolded."""
        if (fold := self.folds.pinned) is not None:
            self.follow = False
            self.open.add(fold)
            self.at, self._fresh = (fold, 0), True

    def text(self, width: int, height: int) -> list[tuple[str, str]]:
        from twinloop.render import _fit

        rows = self.layout(width)
        self.line = None
        if not rows:
            return [("class:status", "  nothing yet")]
        at = self.where(width)
        if self._fresh:
            self.top, self._fresh = at, False
        self.top = max(0, min(max(min(self.top, at), at - height + 1), len(rows) - height))
        self.line = at - self.top
        out: list[tuple[str, str]] = []
        for i, (fold, row) in enumerate(rows[self.top:self.top + height], self.top):
            here = " class:view.here" if i == at else ""
            if row == 0:
                note = f"{fold.lines} line{'s' * (fold.lines != 1)}" if fold.note is None else fold.note
                count = (f" · {note}" if note else "") + " · ✗ failed" * fold.error
                title = _fit(f"{'▾' if fold in self.open else '▸'} {fold.title}", max(4, width - len(count) - 1))
                out += [("class:view.error" + here if fold.error else "class:view.title" + here, title), ("class:status" + here, count)]
            else:
                out += [("class:status" + here, "  │ "), (here.strip(), fold.rows(width - 4)[row - 1])]
            out.append(("", "\n"))
        return out[:-1]

    def selected(self, width: int, most: int) -> list[str]:
        """Which one you're at and its whole title, for the header."""
        self.where(width)
        items, fold = self.folds.all, self.at[0]
        if not items:
            return [" no outputs yet"]
        if fold not in items:
            fold = items[0]
        rows = wrapped(f"{items.index(fold) + 1} of {len(items)} · {fold.title}", width - 1)
        return [" " + row for row in rows[:most - 1]] + [" " + rows[most - 1] + "…" * (len(rows) > most)] if len(rows) >= most else \
            [" " + row for row in rows]


def _about(run: Run) -> str:
    from twinloop.render import _elapsed

    return f" · {run.steps} step{'s' * (run.steps != 1)} · {_elapsed(run.seconds)}"


def tab_names(runs: Runs, current: Run | None = None, only_active: bool = False, width: int = 80) -> list[tuple[str, str]]:
    """[main]│ ⠋ reviewer · 12 steps · 1m20s, for the line under the box and
    the tabs. The one you're in has brackets. Names are cut to fit the width."""
    from rich.cells import cell_len

    from twinloop.render import _fit

    def tab(text: str, on: bool) -> tuple[str, str]:
        return ("class:tab.on", f"[{text}]") if on else ("class:tab", f" {text} ")

    out = [tab("main", current is None)]
    every = (runs.active if only_active else runs.items)[::-1]  # the latest first
    first = max(0, min(every.index(current) - 1, len(every) - TABS)) if current in every else 0
    before = f"│ ‹{first} " if first else ""
    after = f"│ {rest}› " if (rest := len(every) - first - TABS) > 0 else ""
    some = every[first:first + TABS]
    left = width - 6 - len(before) - len(after) - 5 * len(some)
    labels: dict[Run, str] = {}
    for i, run in enumerate(sorted(some, key=lambda r: cell_len(r.label))):  # what a short name doesn't need goes to the longer ones
        labels[run] = _fit(run.label, max(4, left // (len(some) - i)))
        left -= cell_len(labels[run])
    for run in some:
        if (run is current or not run.how) and (about := _about(run)) and len(about) <= left:
            labels[run] += about
            left -= len(about)
    if before:
        out.append(("class:status.hint", before))
    for run in some:
        out += [("class:status.hint", "│"), tab(f"{run.mark} {labels[run]}", run is current)]
    if after:
        out.append(("class:status.hint", after))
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

    def to_list(self) -> None:
        """To the main agent's task list, if there is one."""
        if self.folds.pinned is not None:
            self.current = None
            self.tab.to_pinned()

    def top(self, width: int, height: int) -> list[list[tuple[str, str]]]:
        """The header, line by line."""
        from twinloop.render import _fit

        view, run = self.tab, self.current or self.runs.main  # tab first: it leaves a run that was dropped
        out = [tab_names(self.runs, self.current, width=width)] if self.runs.items else []
        name = f" {run.mark} {run.title} · {run.state}"
        about = _about(run) if run.how not in (IDLE, EARLIER) and width >= 60 else ""
        task = f" · {run.task}" if run.task else ""
        out.append([("class:view.agent", name), ("class:view.about", _fit(about + task, max(0, width - len(name) - 1)))])
        if run is self.runs.main and (todo := self.folds.pinned) is not None:
            hint = " · t shows it"
            out.append([("class:view.about", _fit(f" {todo.title}", max(0, width - len(hint) - 1))), ("class:status.hint", hint)])
        out += [[("class:view.selected", row)] for row in view.selected(width - len(MARK), max(1, height // 3))]
        if height >= 12:
            out.append([("class:view.rule", "─" * width)])
        return out

    def body(self, width: int, height: int) -> list[tuple[str, str]]:
        """The outputs, with a mark and a bar as wide as the screen where you are."""
        from prompt_toolkit.formatted_text import fragment_list_width, split_lines

        out: list[tuple[str, str]] = []
        for i, line in enumerate(split_lines(self.tab.text(width - len(MARK), height))):
            here = i == self.tab.line
            style = "class:view.here" if here else ""
            row = [(style, MARK if here else " " * len(MARK)), *line]
            out += [("", "\n")] * bool(i) + row
            if here:
                out.append((style, " " * max(0, width - fragment_list_width(row))))
        return out

    async def run(self, *, waiting: Callable[[], bool], tab: Callable[[], None], pressed: Callable[[], None], style: Any,
                  **app: Any) -> bool:
        """Until you go back. True: Ctrl+C."""
        from prompt_toolkit.application import Application
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import HSplit, Layout, Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        kb = KeyBindings()

        def top() -> list[list[tuple[str, str]]]:
            s = view.output.get_size()
            return self.top(s.columns, s.rows)

        def size() -> tuple[int, int]:
            """Of the outputs' part of the screen."""
            s = view.output.get_size()
            return s.columns, max(1, s.rows - 1 - len(top()))

        def lines() -> int:  # as the tab counts them: without the mark
            return size()[0] - len(MARK)

        def on(*keys: str) -> Callable[[Callable[[], None]], None]:
            def add(do: Callable[[], None]) -> None:
                for key in keys:
                    kb.add(key, eager=key != "escape")(lambda event: do())
            return add

        def go(by: int) -> None:
            self.tab.move(self.tab.where(lines()) + by, lines())

        def end() -> None:
            self.tab.move(len(self.tab.layout(lines())), lines())
            self.tab.follow = self.current is not None and not self.current.how

        on("up", "k")(lambda: go(-1))
        on("down", "j")(lambda: go(1))
        on("pageup", "c-b", "c-u")(lambda: go(1 - size()[1]))
        on("pagedown", "c-f", "c-d")(lambda: go(size()[1] - 1))
        on("g", "home")(lambda: self.tab.move(0, lines()))
        on("G", "end")(end)
        on("n")(lambda: self.tab.step(1))
        on("p")(lambda: self.tab.step(-1))
        on("t")(self.to_list)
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
            layout=Layout(HSplit([Window(FormattedTextControl(lambda: [p for row in top() for p in [*row, ("", "\n")]][:-1]), height=lambda: len(top())),
                                  Window(FormattedTextControl(lambda: self.body(*size()), focusable=True, show_cursor=False)),
                                  Window(FormattedTextControl(status), height=1)])),
            key_bindings=kb, style=style, full_screen=True, refresh_interval=0.2, **app)
        view.ttimeoutlen = 0.05
        view.key_processor.before_key_press += lambda _: pressed()
        return await view.run_async(handle_sigint=False)
