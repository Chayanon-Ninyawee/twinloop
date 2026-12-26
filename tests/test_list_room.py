"""Room for the command line and its list when the input box is at the bottom
of the screen: the box moves up over the output instead of making the terminal
scroll, and the rows it covered come back (tail.py, PromptInput._before_render).
Before, the terminal scrolled, and empty rows stayed under the box."""

import fcntl
import os
import signal
import struct
import termios

from tests.test_busy_terminal import COLS, ROWS, start  # noqa: F401


def cells(t):
    """Every cell as it looks: a space has no color of its own, only a background."""
    def look(c):
        how = dict(getattr(c, "look", ()) or ())
        return (str(c), tuple(sorted((k, v) for k, v in how.items() if c != " " or k in ("bg", "reverse"))))
    return [[look(c) for c in row] for row in t.lines]


def at_the_bottom(t, tasks=8):
    for i in range(tasks):
        t.pump(0.4)
        t.send(f"again {i}\x13")
        t.until(f"again {i}")
        t.pump(0.6)
    assert len(t.screen.split("\n")) == ROWS, "the box is in the last rows"


def open_list(t, typed=":r"):
    t.send("\x1b")
    t.send(typed)
    t.pump(0.5)


def test_the_list_covers_output_and_gives_it_back(start):
    t = start("run")
    t.until("completed")
    at_the_bottom(t)
    before, text, scrolled = cells(t), t.screen, len(t.past)
    open_list(t)
    now = t.screen.split("\n")
    assert [row.split()[0] for row in now[-5:-1]] == [":run", ":review", ":rewind", ":remember"] and now[-6] == ":r"
    assert len(t.past) == scrolled and now[:ROWS - 10] == text.split("\n")[:ROWS - 10], "nothing scrolled: only the box moved up"
    t.send("\x1b")
    t.pump(0.5)
    t.send("i")  # as it was before: typing
    t.pump(0.3)
    assert t.screen == text and cells(t) == before and len(t.past) == scrolled
    assert len(t.screen.split("\n")) == ROWS, "no empty rows under the box"


def test_the_list_gets_shorter_while_you_type(start):
    t = start("run")
    t.until("completed")
    at_the_bottom(t)
    before, scrolled = cells(t), len(t.past)
    open_list(t)
    four = t.screen.split("\n")
    t.send("e")
    three = t.screen.split("\n")
    assert ":review" in t.screen and ":run " not in t.screen and len(t.past) == scrolled
    assert three[-5] == ":re" and four[-6] == ":r"
    top = lambda rows: next(n for n, row in enumerate(rows) if row.startswith("╭"))  # noqa: E731
    assert top(three) == top(four) + 1 and three[:top(four)] == four[:top(four)], "one row less is covered"
    t.send("\x1b")
    t.pump(0.5)
    t.send("i")
    t.pump(0.3)
    assert cells(t) == before and len(t.past) == scrolled


def test_with_room_under_the_box_nothing_is_covered(start):
    t = start("run")
    t.until("completed")
    t.pump(0.5)
    before, text = cells(t), t.screen
    open_list(t)
    assert all(row in t.screen for row in text.split("\n")[:-4]) and ":remember" in t.screen
    t.send("\x1b")
    t.pump(0.5)
    t.send("i")
    t.pump(0.3)
    assert cells(t) == before


def test_a_command_from_the_list_prints_after_what_was_covered(start):
    t = start("run")
    t.until("completed")
    at_the_bottom(t)
    open_list(t, ":he")
    assert "  :help  list commands" in t.screen
    t.send("lp\r")
    t.until(":w         send the task")
    t.pump(0.5)
    rows = t.everything.split("\n")
    asked = [n for n, row in enumerate(rows) if row.startswith(" you ❯ again ")]
    assert [rows[n] for n in asked] == [f" you ❯ again {i}" for i in range(8)], "each once, in their order"
    assert rows[asked[-1] + 1:asked[-1] + 5] == ["Hi.", "✓ completed  fake-small · 1.6k in · 1 out", "", ":help"]
    assert len(t.screen.split("\n")) == ROWS


def test_output_that_comes_while_the_list_is_open(start):
    t = start("work")
    t.until("Thinking…")
    t.send("\x1b")
    t.send(":help\r")  # fills the screen: the box is at the bottom from here
    t.until(":w         send the task")
    open_list(t)
    assert ":remember" in t.screen
    t.until("Looking.")       # printed above the box, under what the box covers
    assert ":remember" in t.screen and len(t.screen.split("\n")) == ROWS, "the list is still open, at the bottom"
    t.send("\x1b")
    t.until("completed")
    t.pump(1.0)
    rows = [row for row in t.everything.split("\n")]
    for once in ("Looking.", "All finished.", "  :help      list commands", "  :exit      quit"):
        assert sum(row.startswith(once) for row in rows) == 1, once
    order = [next(n for n, row in enumerate(rows) if row.startswith(what)) for what in ("  :exit      quit", "Looking.", "All finished.")]
    assert order == sorted(order)
    assert "" not in rows[order[0]:order[2]], "no empty rows between them"


def test_code_with_a_background_and_a_link_come_back_as_they_were(start):
    t = start("code")
    t.until("completed")
    t.pump(0.5)
    t.send("\x1b")
    t.send(":help\r")
    t.until(":w         send the task")
    t.pump(0.5)
    t.send("i")
    t.send("again\x13")
    t.until("See the docs")
    t.until("completed")
    t.pump(0.8)
    before, text = cells(t), t.screen
    assert any(dict(look).get("bg") for row in before[-12:-4] for _, look in row), "rows of code are right above the box"
    open_list(t, ":")  # the longest list
    assert "See the docs" not in t.screen
    t.send("\x1b")
    t.pump(0.5)
    t.send("i")
    t.pump(0.3)
    assert t.screen == text and cells(t) == before


def test_another_width_while_the_list_is_open_loses_nothing(start):
    t = start("run")
    t.until("completed")
    at_the_bottom(t)
    open_list(t)
    fcntl.ioctl(t.fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS - 10, 0, 0))
    os.kill(t.pid, signal.SIGWINCH)
    t.pump(1.0)
    t.send("\x1b")
    t.pump(0.5)
    rows = t.everything.split("\n")
    assert [row for row in rows if row.startswith(" you ❯ again ")] == [f" you ❯ again {i}" for i in range(8)]
    assert sum(row.startswith("✓ completed") for row in rows) == 9
    open_list(t)  # and it goes on working, the old way or the new one
    assert ":remember" in t.screen
    t.send("\x1b")
    t.send(":q\r")
    t.until("HISTORY")


def test_after_ctrl_l_nothing_is_written_back(start):
    t = start("run")
    t.until("completed")
    at_the_bottom(t)
    t.send("\x0c")
    t.pump(0.5)
    assert "again" not in t.screen and "Type a task" in t.screen
    open_list(t)
    t.send("\x1b")
    t.pump(0.5)
    assert "again" not in t.screen and ":remember" not in t.screen


def test_the_box_closes_under_the_open_list(start):
    """Ctrl+C ends the task and its box at once, list or not: what the box covered is written back first."""
    t = start("slow")
    t.until("Thinking…")
    t.send("\x1b")
    t.send(":help\r")
    t.until(":w         send the task")
    t.pump(0.5)
    open_list(t)
    assert ":remember" in t.screen and "  :exit      quit" not in t.screen, "the end of the help is under the box"
    os.kill(t.pid, signal.SIGINT)
    t.pump(1.5)  # the task's box is closed, and the next one opens with the command line as it was
    assert ":remember" in t.screen and "cancelled" not in t.everything, "what is printed meanwhile is under the list too"
    t.send("\x1b")
    t.until("cancelled")
    t.pump(0.5)
    rows = t.everything.split("\n")
    for once in ("  :help      list commands", "  :exit      quit", "  :w         send the task (or Ctrl+S)"):
        assert sum(row.startswith(once) for row in rows) == 1, once
    end = next(n for n, row in enumerate(rows) if row.startswith("command line (Ctrl+J"))
    assert rows[end - 3].startswith("  :w  ") and "cancel" in "\n".join(rows[end + 1:end + 4]), rows[end - 3:end + 5]
    assert len(t.screen.split("\n")) == ROWS
