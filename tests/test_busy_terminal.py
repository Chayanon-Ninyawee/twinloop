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
from twinloop.engines.fake import FakeEngine, Say, Think, UseTool, Wait, WaitFor
from twinloop.gate import PermissionGate
from twinloop.inputs import PromptInput
from twinloop.log import EventLog
from twinloop.ui import Repl

tmp = Path(sys.argv[1])
SCRIPTS = {
    # It goes on when the test says so (go_on): with fixed times it was over before a slow test had looked.
    "work": [Think("I should look at the parser first."), WaitFor(tmp / "go-1"), Say("Looking."),
             UseTool("Read", {"file_path": "a.py"}), WaitFor(tmp / "go-2"), Say("All finished.")],
    "ask": [Wait(1.0), UseTool("Bash", {"command": "git commit -qm hi"}), Say("All finished.")],
    "slow": [Think("Pondering."), Wait(30), Say("never")],
    "view": [UseTool("Bash", {"command": "ls"}, "\\n".join(f"row {i}" for i in range(1, 101))), Wait(2), Say("All finished.")],
    "review": [UseTool("Bash", {"command": "echo n >> n.txt"}), Say("Made it.")],
    "run": [Say("Hi.")],
    "ponder": [Think("\\n".join(f"thought {i} about it" for i in range(1, 7))), Wait(1.5), UseTool("Read", {"file_path": "a.py"}), Wait(1.5), Say("Short.")],
    "code": [Say("Before.\\n\\n```sh\\necho " + "long " * 30 + "\\necho short\\n```\\n\\nSee [the docs](https://example.com/docs) and **this**.")],
    "long": [UseTool("Bash", {"command": "ls"}, "\\n".join(f"row {i}" for i in range(1, 101))), Wait(2.5), Say("Next."),
             UseTool("Bash", {"command": "git commit -qm hi"}), Say("All finished.")],
    "goal": [UseTool("Bash", {"command": "echo n >> n.txt"}), Say("I think so.")],
}

async def main():
    project = tmp / "proj"
    project.mkdir()
    log = EventLog(tmp / "logs")
    gate = PermissionGate(project, log, approval_timeout=20, box=sys.argv[2] in ("goal", "run", "review"))
    eng = FakeEngine(gate, SCRIPTS[sys.argv[2]])
    repl = Repl(eng, log, None, gate=gate)
    if sys.argv[2] == "review":
        def reviewer():
            r = FakeEngine(gate.for_review(20), [])
            run = r.run
            def go(text):
                mark = text.rsplit("VERDICT ", 1)[1].split(":")[0]
                r.script = [Think("Let me look."), Wait(2), UseTool("Read", {"file_path": "n.txt"}), Say("Point one is fine."), Wait(4),
                            Say(f"SUMMARY: All there.\\nVERDICT {mark}: MET")]
                return run(text)
            r.run = go
            return r
        repl.review_engine = reviewer
    repl.input = PromptInput(model_names=repl.model_choices, toolbar=repl.toolbar, history_file=tmp / "history")
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, repl.on_sigint)
    await repl.loop()
    print("HISTORY", eng.history, "RAN", len(eng.executed))

asyncio.run(main())
'''
SEQ = re.compile(r"\x1b\[([?>]?)([\d;]*)([A-Za-z])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>78]")


class Cell(str):
    """A character on the screen, with the look it was drawn with."""

    look = frozenset()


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
        self.normal = None  # the normal screen, while a program shows the other one
        self.buf = ""
        self.look = {}  # what the latest codes set: fg, bg, bold, dim, reverse ...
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
                self.lines[self.y][self.x] = cell = Cell(c)
                cell.look = frozenset(self.look.items())
                self.x += 1

    def blank(self):
        if "bg" not in self.look:
            return " "
        cell = Cell(" ")
        cell.look = frozenset({("bg", self.look["bg"])})
        return cell

    def down(self):
        if self.y == ROWS - 1:
            self.past.append("".join(self.lines.pop(0)).rstrip())
            self.lines.append([" "] * COLS)
        else:
            self.y += 1

    def sgr(self, codes):
        codes = [int(c or 0) for c in codes.split(";")]
        while codes:
            c = codes.pop(0)
            if c == 0:
                self.look = {}
            elif c in (38, 48):
                n = 3 if codes[0] == 2 else 1
                self.look["fg" if c == 38 else "bg"] = tuple(codes[:n + 1])
                del codes[:n + 1]
            elif 30 <= c <= 37 or 90 <= c <= 97:
                self.look["fg"] = c
            elif 40 <= c <= 47 or 100 <= c <= 107:
                self.look["bg"] = c
            elif c in (39, 49):
                self.look.pop("fg" if c == 39 else "bg", None)
            elif c in (1, 2, 7):
                self.look[{1: "bold", 2: "dim", 7: "reverse"}[c]] = True

    def csi(self, private, args, op):
        n = int(args.split(";")[0] or 0) if args else 0
        step = max(1, n)
        if private == "?" and n == 1049:  # the other screen, and back
            if op == "h":
                self.normal, self.lines, self.x, self.y = (self.lines, self.x, self.y), [[" "] * COLS for _ in range(ROWS)], 0, 0
            elif self.normal:
                (self.lines, self.x, self.y), self.normal = self.normal, None
        if private:
            return
        if op == "m":
            self.sgr(args)
        elif op == "A":
            self.y = max(0, self.y - step)
        elif op == "B":
            self.y = min(ROWS - 1, self.y + step)
        elif op == "C":
            self.x = min(COLS - 1, self.x + step)
        elif op == "D":
            self.x = max(0, min(self.x, COLS - 1) - step)
        elif op == "H":
            row, _, col = args.partition(";")
            self.y, self.x = min(ROWS, int(row or 1)) - 1, min(COLS, int(col or 1)) - 1
        elif op == "G":
            self.x = step - 1
        elif op == "K":  # in the background color that is on, as terminals do it
            start = self.x if n == 0 else 0
            self.lines[self.y][start:] = [self.blank() for _ in range(COLS - start)]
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

    def when(self, there, what, seconds=15):
        """Wait until the screen is like this, however long the computer takes to draw it."""
        end = time.monotonic() + seconds
        while not there():
            assert time.monotonic() < end, f"{what}:\n{self.everything}"
            self.pump(0.05)

    def quiet(self, still=0.3, seconds=15):
        """Wait until nothing more is drawn."""
        end = time.monotonic() + seconds
        while select.select([self.fd], [], [], still)[0]:
            assert time.monotonic() < end, f"it never stops drawing:\n{self.everything}"
            self.pump(0.05)

    def box(self, after="✓ completed", times=1):
        """Wait until a task is over (or so many are) and the input box is open again under
        its last line. Between the task's box and this one the terminal itself takes the
        keys: it shows them (^[:q) and turns Enter into a new line, so twinloop never
        runs what was typed too early. A fixed wait was too short on a busy computer."""
        def there():
            rows = self.screen.split("\n")
            at = max((n for n, row in enumerate(rows) if row.startswith(after)), default=None)
            return at is not None and self.everything.count(after) >= times and any(row.startswith("╭") for row in rows[at + 1:])

        self.when(there, f"no input box under {after!r} ({times} of them)")
        self.quiet()


@pytest.fixture
def start(tmp_path):
    terms = []
    (tmp_path / "app.py").write_text(APP)
    src = str(Path(__file__).parents[1] / "src")

    def go(script):
        t = Term(["/usr/bin/env", f"PYTHONPATH={src}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), script])
        terms.append(t)
        t.go_on = lambda n: (tmp_path / f"go-{n}").touch()  # the "work" script waits for these
        t.until("INSERT")
        t.send("do it\x13")
        return t

    yield go
    for t in terms:
        t.go_on = None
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
    t.go_on(1)
    t.until("❯ also check b.py")        # the agent read it
    # Not at once: the line is printed first and the box drawn again under it after that.
    t.when(lambda: "↳ queued" not in t.screen and "half a tho" in t.screen, "it still waits in the box, or what was typed is gone")
    t.go_on(2)
    t.box()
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
    t.box()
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
    t.box()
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
    t.box()
    t.send("\x1b")
    t.send(":goal three lines, please")
    t.send("\n")  # Ctrl+J
    t.send("check: sleep 2; test $(wc -l < n.txt) = 3\r")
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


@pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")
@pytest.mark.parametrize("how", ["typed", "pasted"])
def test_a_command_of_several_lines(start, how):
    """A goal ends with a line `check:`. Enter runs the command, so Ctrl+J makes the new line; a paste brings its own."""
    t = start("goal")
    t.box()
    t.send("\x1b")
    if how == "typed":
        t.send(":goal three lines")
        t.send("\n")  # Ctrl+J
        t.send("check: test -e n.txt")
    else:
        t.send(":")
        t.send("\x1b[200~goal three lines\ncheck: test -e n.txt\x1b[201~")
    box = t.screen.split("╰")[-1]
    assert ":goal three lines\ncheck: test -e n.txt\n" in box, "all of it is there to read before it runs"
    assert "Ctrl+J new line" in box and "GOAL" not in t.everything
    t.send("\r")
    t.until("goal reached: the check passed")
    assert "check: test -e n.txt" in t.everything.split("goal reached")[1]


def test_the_list_of_commands_can_be_read(start):
    """Its text was black, prompt_toolkit's own color for it: on a dark terminal that can't be read."""
    t = start("run")
    t.box()
    t.send("\x1b")
    t.send(":g")
    row = next(row for row in t.lines if "".join(row).strip().startswith(":goal  "))
    front = [dict(c.look).get("fg") for c in row if c != " "]
    assert None not in front and not {(5, 0), (5, 16), 30, 90, (2, 0, 0, 0)} & set(front), front
    assert len(set(front)) == 2, "the command in one color, what it does in another"


def test_the_words_a_command_knows_are_listed_after_it(start):
    """Only the commands themselves were listed, nothing after one."""
    t = start("run")
    t.box()
    t.send("\x1b")
    t.send(":goal ")
    listed = [w for w in ("draft", "continue", "also", "out", "drop", "aside", "move", "remove") if any("".join(row).strip().startswith(w + " ") for row in t.lines)]
    assert listed == ["draft", "continue", "also", "out", "drop", "aside", "move", "remove"], t.screen
    t.send("as")
    t.send("\t")
    t.pump(0.3)
    assert ":goal aside" in t.screen


@pytest.mark.parametrize("busy", [False, True])
def test_ctrl_v_makes_a_file_of_the_picture_in_the_clipboard(start, tmp_path, monkeypatch, busy):
    """Its path is put where the cursor is, what you were writing stays, and nothing is asked."""
    from tests.test_picture_files import png

    folder = tmp_path / "bin"
    folder.mkdir()
    (tmp_path / "shot").write_bytes(png())
    (folder / "wl-paste").write_text(f"#!{sys.executable}\nimport sys\nif '--list-types' in sys.argv:\n    print('image/png')\n"
                                     f"else:\n    sys.stdout.buffer.write(open({str(tmp_path / 'shot')!r}, 'rb').read())\n")
    (folder / "wl-paste").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    monkeypatch.setenv("WAYLAND_DISPLAY", "x")
    boxed = APP.replace('box=sys.argv[2] in ("goal", "run", "review")', "box=True")  # the file is one of the dropped files, which the box has
    assert boxed != APP
    (tmp_path / "app.py").write_text(boxed)
    t = start("slow" if busy else "run")
    t.until("Thinking…" if busy else "completed")
    t.pump(0.5)
    t.send("look at  please" + "\x1b[D" * 7)
    t.send("\x16")
    t.until("the picture from the clipboard is a file now")
    t.pump(0.5)
    assert "look at /run/twinloop/dropped/paste-1.png please" in t.screen and "files with your message: paste-1.png (PNG, 3×2, 1 KB)" in t.screen
    assert "HISTORY" not in t.everything and "may the agent" not in t.everything  # nothing was sent by it, and nothing asked
    if not busy:
        t.send("\x13")
        t.until("▣ file: paste-1.png (PNG, 3×2, 1 KB)")
        t.pump(0.5)
        assert "files with your message" not in t.screen


def test_a_key_without_tab_at_the_question_about_a_drop_says_what_is_missing(start, monkeypatch):
    """Over SSH a dropped path asks before anything is uploaded. A key alone answers nothing, and it looked
    as if nothing worked. The command to copy must come in one piece too."""
    monkeypatch.setenv("SSH_CONNECTION", "100.1.1.1 5000 100.105.45.9 22")
    t = start("run")
    t.box()
    t.send("\x1b[200~/home/nobody/Pictures/Screenshots/Screenshot_1.png\x1b[201~")
    t.until("Tab, then y upload")
    t.pump(0.5)
    t.send("y")
    assert "press Tab first , then y upload · n no · t keep it as text" in t.screen
    assert "run this on your own computer" not in t.everything  # it answered nothing
    t.send("\t")
    assert "now: y upload" in t.screen and "press Tab first" not in t.screen
    t.send("y")
    t.until("run this on your own computer")
    t.pump(0.5)
    rows = t.everything.split("\n")
    at = next(i for i, row in enumerate(rows) if row.startswith("scp -r -- "))
    command = rows[at]
    while len(rows[at]) == COLS:  # a full row: the terminal went on in the next one, and copies both as one line
        at += 1
        command += rows[at]
    assert re.search(r"@100\.105\.45\.9:/\S+/upload-[^/\s]+/$", command), command


def test_ctrl_c_still_works_as_a_signal(start):
    t = start("slow")
    t.until("Thinking…")
    os.kill(t.pid, signal.SIGINT)
    t.until("cancelled")


def test_unfolding_a_long_output_while_the_task_goes_on(start):
    t = start("long")
    t.until("row 100")
    t.send("half a tho")
    assert "97 earlier lines · Ctrl+O" in t.everything and "row 97\n" not in t.everything
    t.send("\x0f")
    assert "▾ Bash  ls · 100 lines" in t.screen and "row 1\n" in t.screen and "half a tho" not in t.screen
    t.send("G")
    assert "row 100" in t.screen and "row 1\n" not in t.screen
    t.until("your answer is needed")
    t.send("yay\r")  # none of it answers
    assert "allowed" not in t.everything and "your answer is needed" in t.screen
    t.send("\t")
    t.until("Next.")  # printed meanwhile, in its place
    t.until("n no · e no + why")
    t.pump(0.4)
    assert "▾ Bash" not in t.screen and t.everything.index("Next.") < t.everything.index("needs approval")
    t.send("y")
    t.until("✓ allowed")
    t.box()
    assert "half a tho" in t.screen and t.everything.count("Next.") == 1
    t.send("\x0f")
    t.until("▾ Bash")
    t.send("\x03")  # only leaves it: no task runs
    t.pump(0.5)
    assert "half a tho" in t.screen and "▾ Bash" not in t.screen
    t.send("\x1b")
    t.send(":show\r")
    t.until("▾ Bash")
    t.send("\r")
    assert "▸ Bash  ls · 100 lines" in t.screen and "row 1\n" not in t.screen
    t.send("q")
    t.pump(0.5)
    t.send("\x1b")
    t.send(":q\r")
    t.until("HISTORY ['do it']")


def test_the_view_comes_back_when_the_task_ends(start):
    t = start("view")
    t.until("row 100")
    t.send("\x0f")
    t.until("▾ Bash")
    t.pump(2.5)
    assert "▾ Bash" in t.screen and "completed" not in t.screen
    t.send("q")
    t.until("completed")
    assert t.everything.count("All finished.") == 1


def test_ctrl_c_in_the_view_cancels_the_task(start):
    t = start("view")
    t.until("row 100")
    t.send("\x0f")
    t.until("▾ Bash")
    t.send("\x03")
    t.until("cancelled")


@pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")
def test_watching_the_reviewer(start):
    t = start("review")
    t.box()
    assert "Ctrl+O to watch" not in t.screen
    t.send("\x1b")
    t.send(":goal one line")
    t.send("\n")  # Ctrl+J
    t.send("check: test -e n.txt\r")
    t.until("Ctrl+O to watch")
    assert re.search(r"\[main\]│ . reviewer · \d steps? · \d+s", t.screen)
    t.send("\x0f")
    t.until("Point one is fine.")
    assert "Read  n.txt" in t.screen and "←→ tab" in t.screen
    t.send("\x1b[D")
    assert "Point one" not in t.screen and "nothing yet" in t.screen
    t.send("\x1b[C")
    assert "Point one is fine." in t.screen
    t.until("✓ reviewer")  # the review is over, and you're still there
    t.pump(0.5)
    assert "All there." in t.screen
    t.send("q")
    t.until("goal reached")
    t.pump(0.5)
    assert "Ctrl+O to watch" not in t.screen.split("╭")[-1]
    t.send("\x1b")
    t.send(":q\r")
    t.until("HISTORY")
