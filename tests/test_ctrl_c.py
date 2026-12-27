"""Ctrl+C at the prompt: at once with an empty box; with unsent text, attached
files or a message that waits, the first one only says how to exit. In a
real (pseudo) terminal, as test_busy_terminal.py does it, and with plain
input, where it arrives as a signal."""

import contextlib
import io
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from tests.test_busy_terminal import APP, Term
from tests.test_picture_files import png
from tests.test_ui import scripted
from twinloop import inputs
from twinloop.dropping import Kept
from twinloop.engines.fake import FakeEngine, Say
from twinloop.gate import PermissionGate
from twinloop.inputs import EXIT_AGAIN, PlainInput
from twinloop.ui import Repl

HINT = "not sent yet · Ctrl+C again exits without it"
CTRL_C, CTRL_D, CTRL_S, ESC = "\x03", "\x04", "\x13", "\x1b"
# "stuck": a task that doesn't end when it is cancelled, so the second Ctrl+C finds it still running.
OURS = APP.replace('SCRIPTS = {', 'SCRIPTS = {\n    "stuck": [Think("Pondering."), Wait(30), Say("never")],').replace(
    '    repl = Repl(eng, log, None, gate=gate)',
    '    repl = Repl(eng, log, None, gate=gate)\n'
    '    if sys.argv[2] == "stuck":\n'
    '        async def deaf():\n'
    '            pass\n'
    '        eng.cancel = deaf')
assert OURS.count("stuck") == 2 and "eng.cancel = deaf" in OURS


@pytest.fixture
def start(tmp_path):
    terms = []
    (tmp_path / "app.py").write_text(OURS)
    # A clipboard with a picture in it, for attach(): Ctrl+V makes a file of it (tests/test_picture_files.py).
    folder = tmp_path / "bin"
    folder.mkdir()
    (tmp_path / "shot").write_bytes(png())
    (folder / "wl-paste").write_text(f"#!{sys.executable}\nimport sys\nif '--list-types' in sys.argv:\n    print('image/png')\n"
                                     f"else:\n    sys.stdout.buffer.write(open({str(tmp_path / 'shot')!r}, 'rb').read())\n")
    (folder / "wl-paste").chmod(0o755)

    def go(script="run"):
        t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", f"PATH={folder}:{os.environ['PATH']}", "WAYLAND_DISPLAY=x",
                  sys.executable, str(tmp_path / "app.py"), str(tmp_path), script])
        terms.append(t)
        t.code = None
        t.until("INSERT")
        return t

    yield go
    for t in terms:
        if t.code is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(t.pid, signal.SIGKILL)
            os.waitpid(t.pid, 0)
        os.close(t.fd)


def ended(t, seconds=10.0):
    """Wait until twinloop has ended: its exit code. None: it still runs."""
    end = time.monotonic() + seconds
    while t.code is None and time.monotonic() < end:
        t.pump(0.05)
        pid, status = os.waitpid(t.pid, os.WNOHANG)
        if pid:
            t.code = os.waitstatus_to_exitcode(status)
            t.pump(0.2)  # what it printed last
    return t.code


def still_there(t, seconds=1.0):
    assert ended(t, seconds) is None, t.everything
    assert "bye" not in t.everything and "HISTORY" not in t.everything
    return True


def left_normally(t, history="[]"):
    assert ended(t) == 0, t.everything
    assert "bye" in t.everything and f"HISTORY {history}" in t.everything
    return True


def box(t):
    return t.screen.split("╭")[-1]


# -- an empty box: at once, as before ---------------------------------------------------


def test_an_empty_box_exits_at_once(start):
    t = start()
    t.send(CTRL_C)
    assert left_normally(t) and HINT not in t.everything


def test_only_spaces_and_empty_lines_are_nothing_to_lose(start):
    t = start()
    t.send("  \r ")
    t.send(CTRL_C)
    assert left_normally(t) and HINT not in t.everything


def test_text_that_was_deleted_again_is_nothing_to_lose(start):
    t = start()
    t.send("ab")
    t.send("\x7f\x7f")
    t.send(CTRL_C)
    assert left_normally(t)


# -- text in the box -----------------------------------------------------------------


def test_with_text_the_first_one_only_says_how_to_exit(start):
    t = start()
    t.send("half a thought")
    t.send(CTRL_C)
    t.until(HINT)
    assert still_there(t)
    assert "half a thought" in box(t) and t.screen.count("╭") == 1 and "any other key goes on" in box(t)
    assert "INSERT" not in box(t)  # the line under the box says it, in place of the mode


def test_the_second_one_soon_after_exits(start):
    t = start()
    t.send("half a thought")
    t.send(CTRL_C)
    t.until(HINT)
    t.send(CTRL_C)
    assert left_normally(t)  # as before: nothing was sent


def test_two_in_one_go_exit_too(start):
    t = start()
    t.send("half a thought")
    t.send(CTRL_C + CTRL_C)
    assert left_normally(t)


def test_in_normal_mode_it_is_the_same(start):
    t = start()
    t.send("half a thought" + ESC)
    t.until("NORMAL")
    t.send(CTRL_C)
    t.until(HINT)
    assert still_there(t) and "half a thought" in box(t)
    t.send(CTRL_C)
    assert left_normally(t)


def test_a_key_in_between_starts_over(start):
    t = start()
    t.send("half a thought")
    t.send(CTRL_C)
    t.until(HINT)
    t.send("s")
    assert HINT not in t.screen and "INSERT" in box(t) and "half a thoughts" in box(t)  # the key did what it always does
    t.send(CTRL_C)  # the first again
    assert HINT in t.screen and still_there(t)
    t.send(CTRL_C)
    assert left_normally(t)


@pytest.mark.parametrize("key", [ESC, "\x1b[D", "\r", "\x7f"], ids=["Esc", "left", "Enter", "backspace"])
def test_any_other_key_counts(start, key):
    t = start()
    t.send("half a thought")
    t.send(CTRL_C)
    t.until(HINT)
    t.send(key)
    t.pump(0.3)
    assert HINT not in t.screen
    t.send(CTRL_C)
    assert HINT in t.screen and still_there(t) and "half a though" in box(t)


def test_too_late_is_the_first_one_again(start):
    t = start()
    t.send("half a thought")
    t.send(CTRL_C)
    t.until(HINT)
    t.pump(EXIT_AGAIN + 0.6)
    assert HINT not in t.screen and "INSERT" in box(t)  # the line went away by itself
    t.send(CTRL_C)
    assert HINT in t.screen and still_there(t) and "half a thought" in box(t)
    t.send(CTRL_C)
    assert left_normally(t)


def test_what_it_says_fits_a_narrow_line():
    assert len(" ▲ " + inputs.EXIT_HINT) < 80


# -- attached files, and a message that waits --------------------------------------------


def attach(t):
    """A picture from the clipboard: a file among the dropped files, with its path in the box."""
    t.send("\x16")
    t.until("▣ files with your message: paste-1.png")
    t.pump(0.3)
    assert "/run/twinloop/dropped/paste-1.png" in box(t)
    t.send("\x7f" * 40)  # without the path the box is empty, and the file is still attached
    t.pump(0.3)
    assert "paste-1.png" not in box(t)


def test_an_attached_file_with_an_empty_box(start):
    t = start()
    attach(t)
    t.send(CTRL_C)
    t.until(HINT)
    assert still_there(t) and "▣ files with your message: paste-1.png" in t.screen
    t.send(CTRL_C)
    assert left_normally(t)


def test_once_it_is_removed_the_box_is_empty_again(start):
    t = start()
    attach(t)
    t.send(ESC)
    t.pump(0.7)
    t.send(":drop remove\r")
    t.until("removed paste-1.png")
    t.pump(0.3)
    t.send(CTRL_C)
    assert left_normally(t) and HINT not in t.everything


def test_a_message_that_waited_and_came_back(start):
    """What happened before: the second Ctrl+C, a moment after the task was
    cancelled, ended twinloop, and the message that was back in the box was gone."""
    t = start("slow")
    t.send("do it" + CTRL_S)
    t.until("Thinking…")
    t.send("one more thing" + CTRL_S)
    t.until("↳ queued: one more thing")
    t.send(CTRL_C)
    t.until("cancelled")
    t.until("back in the box")
    t.pump(0.5)
    t.send(CTRL_C)
    t.until(HINT)
    assert still_there(t) and "one more thing" in box(t)
    t.send(CTRL_C)
    assert left_normally(t, "['do it']")


def test_after_a_task_the_box_is_empty_again(start):
    t = start()
    t.send("do it" + CTRL_S)
    t.until("completed")
    t.pump(0.5)
    t.send(CTRL_C)
    assert left_normally(t, "['do it']") and HINT not in t.everything


# -- the keys that stay as they were -----------------------------------------------------


def test_ctrl_d_exits_only_with_an_empty_box(start):
    t = start()
    t.send("half")
    t.send(CTRL_D)
    assert still_there(t) and HINT not in t.screen and "half" in box(t)
    t.send("\x1b[F")  # End: with text, Ctrl+D moved the cursor to the start, as it always did
    t.pump(0.3)
    t.send("\x7f" * 4)
    assert "half" not in box(t)
    t.send(CTRL_D)
    assert left_normally(t) and HINT not in t.everything


@pytest.mark.parametrize("quit", [":q", ":q!"])
def test_q_exits_with_text_and_asks_nothing(start, quit):
    t = start()
    t.send("half a thought" + ESC)
    t.pump(0.7)
    t.send(quit + "\r")
    assert left_normally(t) and HINT not in t.everything


def test_q_after_the_first_ctrl_c_exits_too(start):
    t = start()
    t.send("half a thought")
    t.send(CTRL_C)
    t.until(HINT)
    t.send(ESC)
    t.pump(0.7)
    t.send(":q\r")
    assert left_normally(t)


def test_on_the_command_line_it_only_closes_it(start):
    t = start()
    t.send("half a thought" + ESC)
    t.pump(0.7)
    t.send(":mod")
    assert "COMMAND" in box(t)
    t.send(CTRL_C)
    assert "NORMAL" in box(t) and HINT not in t.screen and still_there(t, 0.5)
    t.send(CTRL_C)  # now the first one in the box
    assert HINT in t.screen and still_there(t, 0.5)
    t.send(":")  # any other key: here it opens the command line again
    t.send(CTRL_C)
    t.send(CTRL_C)
    assert HINT in t.screen and still_there(t, 0.5)


def test_during_a_task_it_cancels_at_once_whatever_is_in_the_box(start):
    t = start("slow")
    t.send("do it" + CTRL_S)
    t.until("Thinking…")
    t.send("half a thought")
    t.send(CTRL_C)
    t.until("^C: cancelling (press again to force quit)")
    t.until("cancelled")
    t.pump(0.5)
    assert HINT not in t.everything and "half a thought" in box(t) and still_there(t, 0.5)


def test_a_first_press_before_the_task_doesnt_count_in_it(start):
    t = start("slow")
    t.send("do it")
    t.send(CTRL_C)
    t.until(HINT)
    t.send(CTRL_S)  # another key, and it sends
    t.until("Thinking…")
    t.send("more")
    t.send(CTRL_C)
    t.until("cancelled")
    t.pump(0.5)
    t.send(CTRL_C)  # and the one that cancelled isn't the first of two at the prompt
    assert HINT in t.screen and still_there(t) and "more" in box(t)


def test_a_second_one_during_a_task_still_force_quits(start):
    t = start("stuck")
    t.send("do it" + CTRL_S)
    t.until("Thinking…")
    t.send("half a thought")
    t.send(CTRL_C)
    t.until("^C: cancelling (press again to force quit)")
    assert still_there(t, 0.5)
    t.send(CTRL_C)
    assert ended(t) == 130 and "^C again: hard exit" in t.everything and "bye" not in t.everything


# -- plain input (a pipe): Ctrl+C is a signal, and a line isn't ours before Enter ------------


def plain(project, log, lines=()):
    out = io.StringIO()
    eng = FakeEngine(PermissionGate(project, log), [Say("ok")])
    return Repl(eng, log, PlainInput(scripted(list(lines))), out, gate=eng.gate), out


def attach_plain(r):
    """As after a drop: a file goes with your next message."""
    r.drops.kept = [Kept("a.png", "a.png (1 KB)")]
    r.drops.next = list(r.drops.kept)


async def test_plain_input_with_nothing_attached_exits_at_once(project, log):
    r, out = plain(project, log)
    r.on_sigint()
    assert r.exit_requested and HINT not in out.getvalue()


async def test_plain_input_with_a_file_attached_asks_once(project, log):
    r, out = plain(project, log)
    attach_plain(r)
    r.on_sigint()
    assert not r.exit_requested and not r._interrupt.is_set()
    assert f"^C: {HINT} · anything you enter goes on" in " ".join(out.getvalue().split())
    r.on_sigint()
    assert r.exit_requested and out.getvalue().count(HINT) == 1


async def test_plain_input_too_late_or_a_line_in_between_starts_over(project, log, monkeypatch):
    r, out = plain(project, log, [":help", "do it"])
    attach_plain(r)
    r.on_sigint()
    assert await r.read_line("", "task") == ":help"  # a line was entered
    r.on_sigint()
    assert not r.exit_requested and out.getvalue().count(HINT) == 2
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + EXIT_AGAIN + 1)
    r.on_sigint()
    assert not r.exit_requested and out.getvalue().count(HINT) == 3
    r.on_sigint()
    assert r.exit_requested


async def test_plain_input_once_it_is_sent_nothing_waits(project, log):
    r, out = plain(project, log, ["do it"])
    attach_plain(r)
    assert r.drops.above()
    await r.loop()  # sends it, then the input ends
    r.exit_requested = False
    r.on_sigint()
    assert r.exit_requested and HINT not in out.getvalue()


async def test_plain_input_during_a_task_it_cancels_as_before(project, log):
    from twinloop.engines.fake import Wait

    r, out = plain(project, log)
    r.engine.script = [Wait(5), Say("never")]
    attach_plain(r)

    async def press():
        import asyncio
        await asyncio.sleep(0.1)
        r.on_sigint()

    import asyncio
    pressing = asyncio.ensure_future(press())
    done = await r.run_one("do it")
    await pressing
    assert done.reason == "cancelled" and "^C: cancelling" in out.getvalue() and HINT not in out.getvalue() and not r.exit_requested
