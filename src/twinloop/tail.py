"""The last rows twinloop printed, as they stand on the screen.

The list of commands needs rows under the input box. At the bottom of the
screen there are none, and a terminal that scrolls for them can't scroll back:
empty rows stay under the box. So the box moves up over the output instead
(inputs.PromptInput._lift), and when the list closes the rows it covered are
written again, from here.

That is only right while these rows are exactly what is on the screen above
the box. So this reads everything that goes to the terminal (render._Screen,
and what the input box prints itself), counts rows as the terminal does (a
line longer than the screen takes several), and forgets all it knows at
anything it can't follow: a code that moves the cursor, a tab, another width.
With nothing known, the box doesn't move, and the list opens as it used to.

Only for drawing: nothing decides by what is in here.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass

from prompt_toolkit.utils import get_cwidth

ROWS = 24  # as many as are kept: more than the command line and its list are tall together
EDGE = 8   # a row with a wide character that ends this close to the edge may have been broken by the terminal
RESET = "\x1b[0m"
NO_LINK = "\x1b]8;;\x1b\\"
# A color or weight (m), the rest of the row in the background that is on (K), a link (OSC 8).
_CODE = re.compile(r"\x1b\[([0-9;:]*)([A-Za-z@`~])|\x1b\]8;[^\x07\x1b]*;[^\x07\x1b]*(?:\x07|\x1b\\)")
_HALF = re.compile(r"\x1b(?:\[[0-9;:]*|\]8;[^\x07\x1b]*(?:\x1b)?)?\Z")  # a code that isn't all here yet


@dataclass
class Row:
    before: str  # the colors and the link that were on where the row begins
    text: str    # what was written into it, codes and all
    goes_on: bool = False  # the terminal went on in the next row by itself: both are one line when you copy them

    def drawn(self) -> str:
        return f"{RESET}{self.before}{self.text}{RESET}{NO_LINK if ']8;' in self.before + self.text else ''}"


def drawn(rows: list[Row]) -> str:
    """The rows again, from the beginning of the first one: the cursor ends up under the last.
    Where the terminal broke a line, it is left to break it again, so the line still copies whole."""
    return "".join(row.drawn() + ("" if row.goes_on else "\r\n") for row in rows)


class Tail:
    def __init__(self) -> None:
        self.rows: deque[Row] = deque(maxlen=ROWS)
        self.width = 0
        self.below: int | None = None  # rows from where the next one goes to the last of the screen; None: not known
        self._x = 0            # cells of the row that is being written
        self._text = ""
        self._before = ""
        self._colors: list[str] = []  # codes since the last reset
        self._link = ""
        self._lost = False     # until the next new line: where the cursor is isn't known
        self._unsure = False   # the row has a character that isn't one cell wide
        self._rest = ""        # the beginning of a code whose end hasn't come
        self.count = 0         # rows begun, ever
        self.forgotten = 0     # how often forget() was called

    def forget(self) -> None:
        """Something reached the screen that this can't follow."""
        self.rows.clear()
        self.below = None
        self.forgotten += 1
        self._text, self._x, self._lost, self._rest, self._unsure = "", 0, True, "", False

    def at_start(self) -> bool:
        """Is the cursor at the beginning of a row, after rows that are known?"""
        return not self._lost and self._x == 0 and not self._text and not self._rest

    def last(self, n: int) -> list[Row] | None:
        """The n rows right above the cursor, or None if they aren't known."""
        if n <= 0 or not self.at_start() or len(self.rows) < n:
            return None
        return list(self.rows)[-n:]

    def seen_at(self, below: int) -> None:
        """The terminal said where the cursor is: so many rows are left, with its own."""
        self.below = max(1, below)

    def _state(self) -> str:
        return "".join(self._colors) + self._link

    def _new_row(self, goes_on: bool = False) -> None:
        if self._lost:
            self._lost = False
        elif self._unsure and self._x > self.width - EDGE:  # it may have taken two rows
            self.rows.clear()
            self.below = None
        else:
            self.rows.append(Row(self._before, self._text, goes_on))
        self._unsure = False
        self.count += 1
        if self.below is not None:
            self.below = max(1, self.below - 1)
        self._text, self._x, self._before = "", 0, self._state()

    def feed(self, s: str, width: int) -> None:
        """What was just written to the terminal, which is `width` cells wide."""
        if width != self.width:  # the terminal has laid everything out anew
            lost = not self.at_start()
            self.forget()
            self.width, self._lost = width, lost
        if width <= 0:
            self.forget()
            return
        s, self._rest = self._rest + s, ""
        if half := _HALF.search(s):
            s, self._rest = s[:half.start()], half[0]
        i, n = 0, len(s)
        while i < n:
            ch = s[i]
            if ch == "\n":
                self._new_row()
            elif ch == "\r":
                if self._x and not s.startswith("\n", i + 1):  # back to the start to write over it
                    self.forget()
            elif ch == "\x1b":
                code = _CODE.match(s, i)
                if code is None or (code[2] and code[2] not in "mK") or (code[2] == "K" and code[1] not in ("", "0")):
                    self.forget()
                    if code is None:
                        i += 1
                        continue
                elif code[2] == "m":
                    if code[1] in ("", "0"):
                        self._colors = []
                    else:
                        self._colors.append(code[0])
                    self._text += code[0]
                elif code[2] == "K":
                    self._text += code[0]
                else:
                    self._link = "" if code[0] in (NO_LINK, "\x1b]8;;\x07") else code[0]
                    self._text += code[0]
                i = code.end()
                continue
            elif ch < " " or ch == "\x7f":
                self.forget()
            else:
                cells = get_cwidth(ch)
                if cells != 1:  # terminals don't agree how wide these are: only safe far from the edge
                    self._unsure = True
                if self._x + cells > width:  # the terminal goes on in the next row
                    if self._unsure:
                        self.forget()
                        i += 1
                        continue
                    self._new_row(goes_on=True)
                self._text += ch
                self._x += cells
            i += 1
