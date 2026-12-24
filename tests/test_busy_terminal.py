"""The real UI in a real (pseudo) terminal, with the scripted engine: what's
on the screen while a task runs and you type."""

import codecs
import fcntl
import os
import pty
import re
import select
import signal
import struct
import sys
import termios
import time
from pathlib import Path

import pytest

from twinloop import sandbox

ROWS, COLS = 30, 90
APP = '''
import asyncio, signal, sys
from pathlib import Path
from twinloop.engines.fake import FakeEngine, Say, Think, UseTool, Wait
from twinloop.gate import PermissionGate
from twinloop.inputs import PromptInput
from twinloop.log import EventLog
from twinloop.ui import Repl

tmp = Path(sys.argv[1])
SCRIPTS = {
    "work": [Think("I should look at the parser first."), Wait(2.5), Say("Looking."),
             UseTool("Read", {"file_path": "a.py"}), Wait(1.0), Say("All finished.")],
    "ask": [Wait(1.0), UseTool("Bash", {"command": "git commit -qm hi"}), Say("All finished.")],
    "slow": [Think("Pondering."), Wait(30), Say("never")],
    "run": [Say("Hi.")],
    "goal": [UseTool("Bash", {"command": "echo n >> n.txt"}), Say("I think so.")],
}

async def main():
    project = tmp / "proj"
    project.mkdir()
    log = EventLog(tmp / "logs")
    gate = PermissionGate(project, log, approval_timeout=20, box=sys.argv[2] in ("goal", "run"))
    eng = FakeEngine(gate, SCRIPTS[sys.argv[2]])
    repl = Repl(eng, log, None, gate=gate)
    repl.input = PromptInput(model_names=repl.model_choices, toolbar=repl.toolbar, history_file=tmp / "history")
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, repl.on_sigint)
    await repl.loop()
    print("HISTORY", eng.history, "RAN", len(eng.executed))

asyncio.run(main())
'''
SEQ = re.compile(r"\x1b\[([?>]?)([\d;]*)([A-Za-z])|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\x1b[=>78]")


class Term:
    """Just enough of a terminal for what rich and prompt_toolkit send."""

    def __init__(self, argv):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execve(argv[0], argv, {**os.environ, "TERM": "xterm-256color", "COLUMNS": str(COLS), "LINES": str(ROWS)})
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        self.lines = [[" "] * COLS for _ in range(ROWS)]
        self.past: list[str] = []  # scrolled off the top
        self.x = self.y = 0
        self.buf = ""
        self.dec = codecs.getincrementaldecoder("utf-8")("replace")

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            if not select.select([self.fd], [], [], left)[0]:
                return
            try:
                data = os.read(self.fd, 65536)
            except OSError:
                return
            self.feed(self.dec.decode(data))

    def feed(self, s):
        s, self.buf = self.buf + s, ""
        i = 0
        while i < len(s):
            c = s[i]
            if c == "\x1b":
                m = SEQ.match(s, i)
                if not m:
                    if len(s) - i < 30:
                        self.buf = s[i:]
                        return
                    i += 1
                    continue
                if m.group(3):
                    self.csi(m.group(1), m.group(2), m.group(3))
                i = m.end()
                continue
            i += 1
            if c == "\n":
                self.down()
            elif c == "\r":
                self.x = 0
            elif c == "\b":
                self.x = max(0, self.x - 1)
            elif c >= " ":
                if self.x >= COLS:
                    self.x = 0
                    self.down()
                self.lines[self.y][self.x] = c
                self.x += 1

    def down(self):
        if self.y == ROWS - 1:
            self.past.append("".join(self.lines.pop(0)).rstrip())
            self.lines.append([" "] * COLS)
        else:
            self.y += 1

    def csi(self, private, args, op):
        n = int(args.split(";")[0] or 0) if args else 0
        step = max(1, n)
        if private:
            return
        if op == "A":
            self.y = max(0, self.y - step)
        elif op == "B":
            self.y = min(ROWS - 1, self.y + step)
        elif op == "C":
            self.x = min(COLS - 1, self.x + step)
        elif op == "D":
            self.x = max(0, min(self.x, COLS - 1) - step)
        elif op == "G":
            self.x = step - 1
        elif op == "K":
            self.lines[self.y][self.x if n == 0 else 0:] = [" "] * (COLS - (self.x if n == 0 else 0))
        elif op == "J":
            self.lines[self.y][self.x:] = [" "] * (COLS - self.x)
            for y in range(self.y + 1, ROWS):
                self.lines[y] = [" "] * COLS
        elif op == "n" and n == 6:
            os.write(self.fd, f"\x1b[{self.y + 1};{self.x + 1}R".encode())

    @property
    def screen(self):
        return "\n".join("".join(row).rstrip() for row in self.lines).rstrip()

    @property
    def everything(self):
        return "\n".join(self.past) + "\n" + self.screen

    def until(self, text, seconds=15):
        end = time.monotonic() + seconds
        while text not in self.everything:
            assert time.monotonic() < end, f"never saw {text!r}:\n{self.everything}"
            self.pump(0.05)

    def send(self, keys):
        os.write(self.fd, keys.encode())
        self.pump(0.3)


@pytest.fixture
def start(tmp_path):
    terms = []
    (tmp_path / "app.py").write_text(APP)
    src = str(Path(__file__).parents[1] / "src")

    def go(script):
        t = Term(["/usr/bin/env", f"PYTHONPATH={src}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), script])
        terms.append(t)
        t.until("INSERT")
        t.send("do it\x13")
        return t

    yield go
    for t in terms:
        try:
            os.kill(t.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(t.pid, 0)
        os.close(t.fd)


def test_progress_box_and_queued_message(start):
    t = start("work")
    t.until("Thinking…")
    assert "I should look at the parser first." in t.screen
    t.send("also check b.py")
    assert "also check b.py" in t.screen and "Ctrl+S queue" in t.screen
    t.send("\x13")
    assert "↳ queued: also check b.py" in t.screen
    t.send("half a tho")
    t.until("❯ also check b.py")        # the agent read it
    assert "↳ queued" not in t.screen and "half a tho" in t.screen
    t.until("completed")
    t.pump(0.5)
    assert t.screen.count("╭") == 1 and "half a tho" in t.screen  # one box, the draft kept
    assert "Working…" not in t.everything and "Thinking…" not in t.everything  # nothing left behind
    assert t.everything.count("All finished.") == 1 and t.everything.count("Looking.") == 1
    t.send("\x1b")
    t.send(":q\r")
    t.until("HISTORY ['do it', 'also check b.py']")


def test_typing_never_answers_an_approval(start):
    t = start("ask")
    t.send("yay a")
    t.until("needs approval")
    t.until("Tab to answer")
    t.send("y yes")
    assert "allowed" not in t.everything and "yay ay yes" in t.screen
    t.send("\t")
    t.until("n no · e no + why")
    t.pump(0.4)
    t.send("y")
    t.until("✓ allowed")
    t.until("completed")
    t.pump(0.5)
    assert "yay ay yes" in t.screen and t.screen.count("╭") <= 2  # the approval panel and the box


def test_ctrl_c_cancels_and_gives_the_message_back(start):
    t = start("slow")
    t.until("Thinking…")
    t.send("one more thing\x13")
    t.send("\x03")
    t.until("cancelled")
    t.until("back in the box")
    t.pump(0.5)
    assert "one more thing" in t.screen.split("╭")[-1]


@pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")
def test_ctrl_c_stops_a_run_command_and_twinloop_stays(start):
    t = start("run")
    t.until("completed")
    t.pump(0.5)
    t.send("\x1b")
    t.send(":run echo started; sleep 60\r")
    t.until("  started")
    t.send("\x03")
    t.until("✗ stopped")
    t.until("doesn't see this output")
    t.pump(0.5)
    t.send("\x1b")
    t.send(":run echo a''gain\r")
    t.until("  again")
    t.until("exit 0")
    t.pump(0.5)
    t.send("\x1b")
    t.send(":q\r")
    t.until("HISTORY ['do it']")


@pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")
def test_a_goal_typed_in_the_box(start):
    t = start("goal")
    t.until("completed")
    t.pump(0.5)
    t.send("\x1b")
    t.send(":check sleep 2; test $(wc -l < n.txt) = 3\r")
    t.until("  check: sleep 2")
    t.pump(0.5)
    t.send("three lines, please")
    t.send("\x1b")
    t.send(":goal\r")
    t.until("GOAL round 1")
    t.until("the check…")
    t.send("and a hint\x13")            # while the check runs
    t.until("round 1: not there yet")
    t.until("❯ and a hint")
    t.until("goal reached")
    t.pump(0.5)
    assert "GOAL" not in t.screen.split("╭")[-1] and "↳ queued" not in t.screen
    t.send("\x1b")
    t.send(":q\r")
    t.until("three lines, please")
    t.until("The user says: and a hint")


def test_ctrl_c_still_works_as_a_signal(start):
    t = start("slow")
    t.until("Thinking…")
    os.kill(t.pid, signal.SIGINT)
    t.until("cancelled")
