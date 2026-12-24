"""Long output, shown short. The screen gets a few lines and a hint; the
rest is kept here, so Ctrl+O (viewer.py) or `:show` can unfold it.

Only for reading: nothing is decided by what is in here, and approvals never
use it (they show everything themselves). It's gone when twinloop ends; the
log has the outputs too.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from twinloop.policy_paths import shown

MOST = 200               # outputs kept
MOST_CHARS = 1_000_000   # of one output
ALL_CHARS = 10_000_000   # of all of them


@dataclass(eq=False)
class Fold:
    title: str  # one line
    text: str
    error: bool = False
    _rows: dict[int, list[str]] = field(default_factory=dict, repr=False)

    @property
    def lines(self) -> int:
        return len(self.text.splitlines())

    def rows(self, width: int) -> list[str]:
        """The text wrapped to the width, so nothing is cut."""
        if width not in self._rows:
            self._rows = {width: [part for line in self.text.expandtabs(4).splitlines() for part in wrapped(line, width)]}
        return self._rows[width]


def wrapped(line: str, width: int) -> list[str]:
    width = max(2, width)
    if line.isascii():
        return [line[i:i + width] for i in range(0, len(line), width)] or [""]
    from rich.cells import chop_cells

    return chop_cells(line, width) or [""]


class Folds:
    def __init__(self) -> None:
        self.items: list[Fold] = []  # the latest last

    def add(self, title: str, text: str, error: bool = False) -> Fold:
        from twinloop.render import clean

        if len(text) > MOST_CHARS:
            half = MOST_CHARS // 2
            text = f"{text[:half]}\n[... {len(text) - 2 * half:,} characters left out here ...]\n{text[-half:]}"
        fold = Fold(shown(title), clean(text).strip("\n"), error)
        self.items.append(fold)
        while len(self.items) > MOST or len(self.items) > 1 and sum(len(f.text) for f in self.items) > ALL_CHARS:
            del self.items[0]
        return fold
