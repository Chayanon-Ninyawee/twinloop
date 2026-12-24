"""Ctrl+O: the folded outputs on a screen of their own, to unfold and read.

It runs inside PromptInput.read(), in place of the box, so there is still
only one prompt that owns the keyboard. No key in here answers anything: when
an approval waits, it says so, and only Tab goes there.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from twinloop.folds import Fold, Folds

HINT = " ↑↓ move · Enter unfold/fold · n p next/previous · g G start/end · q back "


class Viewer:
    """What is unfolded and where you are; kept when the screen has to close
    for a moment (run() again goes on there)."""

    def __init__(self, folds: Folds):
        self.folds = folds
        self.open: set[Fold] = set(folds.items[-1:])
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
        key = (width, tuple(map(id, items)), frozenset(map(id, self.open)))
        if key != self._key:
            self._key, self._list, self._start = key, [], {}
            self.open &= set(items)
            for f in items:
                self._start[f] = len(self._list)
                self._list += [(f, i) for i in range(1 + (len(f.rows(width - 4)) if f in self.open else 0))]
        return self._list

    def where(self, width: int) -> int:
        rows = self.layout(width)
        fold, row = self.at
        if fold not in self._start:  # too old: dropped meanwhile
            return 0
        return min(self._start[fold] + row, len(rows) - 1)

    def move(self, to: int, width: int) -> None:
        if rows := self.layout(width):
            self.at = rows[max(0, min(to, len(rows) - 1))]

    def toggle(self) -> None:
        fold = self.at[0]
        if fold is not None:
            self.open ^= {fold}
            self.at = (fold, 0)

    def step(self, by: int) -> None:
        """To the next or previous output; back to the title of this one first."""
        items, (fold, row) = self.folds.items, self.at
        if fold in items:
            i = items.index(fold) + (0 if by < 0 and row else by)
            self.at = (items[max(0, min(i, len(items) - 1))], 0) if 0 <= i < len(items) else self.at

    def text(self, width: int, height: int) -> list[tuple[str, str]]:
        from twinloop.render import _fit

        rows = self.layout(width)
        if not rows:
            return [("class:status", "  no long output yet")]
        at = self.where(width)
        if self._fresh:
            self.top, self._fresh = at, False
        self.top = max(0, min(max(min(self.top, at), at - height + 1), len(rows) - height))
        out: list[tuple[str, str]] = []
        for i, (fold, row) in enumerate(rows[self.top:self.top + height], self.top):
            here = " class:view.here" if i == at else ""
            if row == 0:
                count = f" · {fold.lines} line{'s' * (fold.lines != 1)}"
                title = _fit(f"{'▾' if fold in self.open else '▸'} {fold.title}", max(4, width - len(count) - 1))
                out += [("class:view.error" + here if fold.error else "class:view.title" + here, title), ("class:status" + here, count)]
            else:
                out += [("class:status" + here, "  │ "), (here.strip(), fold.rows(width - 4)[row - 1])]
            out.append(("", "\n"))
        return out[:-1]

    # -- the screen

    async def run(self, *, waiting: Callable[[], bool], tab: Callable[[], None], pressed: Callable[[], None], style: Any,
                  **app: Any) -> bool:
        """Until you go back. True: Ctrl+C."""
        from prompt_toolkit.application import Application
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import HSplit, Layout, Window
        from prompt_toolkit.layout.controls import FormattedTextControl

        kb = KeyBindings()

        def size() -> tuple[int, int]:
            s = view.output.get_size()
            return s.columns, max(1, s.rows - 1)

        def on(*keys: str) -> Callable[[Callable[[], None]], None]:
            def add(do: Callable[[], None]) -> None:
                for key in keys:
                    kb.add(key, eager=key != "escape")(lambda event: do())
            return add

        def go(by: int) -> None:
            self.move(self.where(size()[0]) + by, size()[0])

        on("up", "k")(lambda: go(-1))
        on("down", "j")(lambda: go(1))
        on("pageup", "c-b", "c-u")(lambda: go(1 - size()[1]))
        on("pagedown", "c-f", "c-d")(lambda: go(size()[1] - 1))
        on("g", "home")(lambda: self.move(0, size()[0]))
        on("G", "end")(lambda: self.move(len(self.layout(size()[0])), size()[0]))
        on("n")(lambda: self.step(1))
        on("p")(lambda: self.step(-1))
        on("enter", "space")(self.toggle)
        on("q", "c-o", "escape")(lambda: view.exit(result=False))
        on("c-c")(lambda: view.exit(result=True))
        on("tab")(lambda: tab() if waiting() else None)

        def status() -> list[tuple[str, str]]:
            return [("class:status.waiting", " ▲ your answer is needed · Tab goes there")] if waiting() else [("class:status.hint", HINT)]

        view: Application[bool] = Application(
            layout=Layout(HSplit([Window(FormattedTextControl(lambda: self.text(*size()), focusable=True, show_cursor=False)),
                                  Window(FormattedTextControl(status), height=1)])),
            key_bindings=kb, style=style, full_screen=True, refresh_interval=0.2, **app)
        view.ttimeoutlen = 0.05
        view.key_processor.before_key_press += lambda _: pressed()
        return await view.run_async(handle_sigint=False)
