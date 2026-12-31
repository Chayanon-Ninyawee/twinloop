"""Who is speaking, which agent this is and what is selected: the real UI in a
pseudo terminal of 80 columns, with colors and with NO_COLOR. The tests look
at the drawn cells: their characters, background and attributes."""

import os
import re
import signal
import sys
from pathlib import Path

import pytest

import tests.test_busy_terminal as terminal
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_subagents import Kids
from tests.test_subagents import start as start_subagents
from twinloop import look
from twinloop.events import MessageRead, Text
from twinloop.folds import Folds
from twinloop.runs import Runs
from twinloop.transcript import load_turns
from twinloop.viewer import Screen, tab_names

COLS = 80
APP = '''
import asyncio, signal, sys
from pathlib import Path
from twinloop.engines.fake import FakeEngine, Say, Think, UseTool, Wait
from twinloop.events import Done, MessageRead, Text, ToolRequest, ToolResult
from twinloop.gate import PermissionGate
from twinloop.inputs import PromptInput
from twinloop.log import EventLog
from twinloop.transcript import Turn
from twinloop.ui import Repl

tmp, script = Path(sys.argv[1]), sys.argv[2]
REPLY = "# A heading\\\\n\\\\nyou ❯ I am not you\\\\n\\\\n`you ❯ me neither` and\\\\n\\\\n```\\\\nyou ❯ nor me\\\\n```\\\\n\\\\n> you ❯ quoted\\\\n\\\\n| you ❯ | cell |\\\\n|---|---|\\\\n| a | b |"
LONG = "\\\\n".join(f"row {i}" for i in range(1, 101))
SCRIPTS = {
    "talk": [Say(REPLY), Wait(2.5), UseTool("Read", {"file_path": "you ❯ a.py"}), Wait(1), Say("All finished.")],
    "old": [Say("Hi.")],
    "view": [UseTool("Bash", {"command": f"ls {i}"}, LONG) for i in range(1, 17)]
            + [UseTool("Read", {"file_path": "src/" + "deep/" * 24 + "the_end.py"}, LONG), Say("All finished.")],
    "tabs": [UseTool("Bash", {"command": "ls"}, LONG), Wait(2.5), UseTool("Bash", {"command": "git commit -qm hi"}), Say("All finished.")],
    "fails": [UseTool("Bash", {"command": "ls"}, LONG), Say("All finished.")],
}

async def main():
    project = tmp / "proj"
    project.mkdir()
    log = EventLog(tmp / "logs")
    gate = PermissionGate(project, log, approval_timeout=20, box=False)
    repl = Repl(FakeEngine(gate, SCRIPTS[script]), log, None, gate=gate)
    repl.input = PromptInput(model_names=repl.model_choices, toolbar=repl.toolbar, history_file=tmp / "history")
    if script == "old":
        repl.show_transcript([Turn("the old question\\\\nin two lines", [ToolRequest("1", "Read", {"file_path": "x.py"}), MessageRead("m", "an old hint"),
                                                                       Text("# A heading\\n\\n`you ❯ nor me`"), Done("completed")])], "abcdef123456")
    if script == "tabs":
        for how, task in (("completed", "compare the parsers in src/parse"), ("error", "look for TODO comments"),
                          ("", "find \\\\x1b[2J│ [✓ main] every caller of load()")):
            run = repl.runs.start("sub-agent", task)
            run.event(ToolRequest("1", "Read", {"file_path": "a.py"}))
            run.event(ToolResult("1", LONG))
            if how:
                run.event(Done(how))
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, repl.on_sigint)
    await repl.loop()
    print("HISTORY", repl.engine.history)

asyncio.run(main())
'''.replace("\\\\", "\\")


@pytest.fixture(params=["color", "NO_COLOR"])
def start(request, tmp_path, monkeypatch):
    monkeypatch.setattr(terminal, "COLS", COLS)
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.delenv("NO_COLOR", raising=False)
    if request.param == "NO_COLOR":
        monkeypatch.setenv("NO_COLOR", "1")
    (tmp_path / "app.py").write_text(APP)
    terms = []

    def go(script, first="do it\x13"):
        src = str(Path(__file__).parents[1] / "src")
        t = terminal.Term(["/usr/bin/env", f"PYTHONPATH={src}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), script])
        t.plain = request.param == "NO_COLOR"
        terms.append(t)
        t.until("INSERT")
        t.send(first)
        return t

    yield go
    for t in terms:
        try:
            os.kill(t.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(t.pid, 0)
        os.close(t.fd)


def text(row):
    return "".join(row).rstrip()


def block(row):
    """What sets this whole line apart (its background, or reverse video), or
    None if any part of it, up to the edge, looks different."""
    looks = {tuple(sorted((k, v) for k, v in getattr(c, "look", ()) if k in ("bg", "reverse", "dim", "bold", "fg"))) for c in row}
    one = dict(looks.pop()) if len(looks) == 1 else {}
    return one if "bg" in one or "reverse" in one else None


def marked(row):
    """Has any cell a background or reverse video?"""
    return any(k in ("bg", "reverse") for c in row for k, _ in getattr(c, "look", ()))


def line(t, what):
    found = [row for row in t.lines if what in text(row)]
    assert len(found) == 1, f"{what!r} is there {len(found)} times:\n{t.screen}"
    return found[0]


def check_plain(t):
    """With NO_COLOR nothing on the screen has a color."""
    if t.plain:
        assert not any(k in ("fg", "bg") for row in t.lines for c in row for k, _ in getattr(c, "look", ()))


# -- who is speaking ---------------------------------------------------------------------


def test_my_messages_are_blocks_and_nothing_else_is(start):
    t = start("talk", "do it\rand this " + "word " * 20 + "\x13")
    t.until("nor me")
    code = line(t, "nor me")
    mine = [row for row in t.lines if marked(row) and row is not code]
    assert text(mine[0]) == " you ❯ do it" and text(mine[1]).startswith("       and this word") and len(mine) == 3
    look_of_mine = block(mine[0])
    assert look_of_mine and all(block(row) == look_of_mine for row in mine), "as wide as the screen, in one look"
    for other in ("I am not you", "me neither", "quoted", "A heading", "you ❯ │ cell" if "you ❯ │ cell" in t.screen else "cell"):
        assert not marked(line(t, other)), other
    # A code block has a background of its own, up to the edge, and nothing in front of its text.
    assert text(code) == ("│ " if t.plain else "") + "you ❯ nor me", "without colors there is no background to tell it by, so it has the bar"
    behind = {dict(getattr(c, "look", ())).get("bg") for c in code}
    assert behind == {None} if t.plain else len(behind) == 1 and behind != {None} and behind != {look_of_mine["bg"]}
    check_plain(t)
    t.until("All finished.")
    t.pump(0.5)
    assert not marked(line(t, "⏺ Read  you ❯ a.py"))
    assert sum(marked(row) for row in t.lines) == len(mine) + (not t.plain)


def test_queued_messages_look_like_mine_but_not_read_yet(start):
    t = start("talk")
    t.until("nor me")
    sent = block(line(t, " you ❯ do it"))
    t.send("first hint\x13")
    one = line(t, "first hint")
    assert text(one) == " you ↳ queued: first hint"  # one: no number
    t.send("second hint\x13")
    assert text(line(t, "first hint")) == " you ↳ queued 1 of 2: first hint"
    assert text(line(t, "second hint")) == " you ↳ queued 2 of 2: second hint"
    waiting = block(line(t, "first hint"))
    assert waiting and waiting == block(line(t, "second hint")) and waiting != sent
    assert "bold" in sent and "bold" not in waiting and (waiting.get("dim") if t.plain else waiting["bg"] != sent["bg"])
    check_plain(t)
    t.until("❯ second hint")  # read
    t.pump(0.3)
    assert "queued" not in t.screen.split("╭")[0].split("do it", 1)[1]  # below the header: the log's path has the test's name
    assert text(line(t, "first hint")) == " you ❯ first hint" and block(line(t, "first hint")) == block(line(t, "second hint")) == sent


def test_an_old_conversation_looks_the_same(start):
    t = start("old", "new one\x13")
    t.until("completed")
    t.pump(0.5)
    new = block(line(t, " you ❯ new one"))
    assert new and block(line(t, " you ❯ the old question")) == block(line(t, "       in two lines")) == block(line(t, " you ❯ an old hint")) == new
    for other in ("x.py", "A heading", "nor me", "Hi."):
        assert not marked(line(t, other)), other


def test_what_you_said_between_two_rounds_of_a_goal_is_in_the_old_conversation(log):
    end = {"engine": "fake", "conversation_id": "c"}
    log.write("task", {"task": "a goal"})
    log.event(Text("one"))
    log.write("turn_end", end)
    log.event(MessageRead("", "a hint"))
    log.write("goal_round", {"task": "round 2"})
    log.event(Text("two"))
    log.write("turn_end", end)
    turns = load_turns(log.path.parent, "c")
    assert [t.task for t in turns] == ["a goal"] and [e.text for e in turns[0].events] == ["one", "a hint", "two"]


def luminance(color):
    parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    parts = [p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("what", look.BLOCKS)
def test_blocks_are_readable_on_light_and_dark(what):
    front, back, *_ = look.BLOCKS[what]  # both are set, so the terminal's own colors don't matter
    assert contrast(front, back) >= 4.5
    assert contrast(back, "#ffffff") >= 1.5 and contrast(back, "#000000") >= 1.5


# -- which agent -------------------------------------------------------------------------


def test_the_header_names_the_agent_its_task_and_how_it_is(start):
    t = start("tabs")
    t.until("97 earlier lines")
    t.send("\x0f")  # opens the one that runs
    tabs, head = text(t.lines[0]), text(t.lines[1])
    assert re.search(r"^ main │\[. 3: find .*│ ✗ 2: look for TODO.*│ ✓ 1: compare the", tabs), tabs
    assert tabs.count("[") == 1 and "\x1b" not in tabs, "a task can't draw a tab of its own"
    on = [i for i, c in enumerate(t.lines[0]) if marked([c])]
    assert on == list(range(tabs.index("["), tabs.index("]") + 1)), "only the active one is marked"
    assert re.match(r"^ . sub-agent 3 · running · 1 step · \d+s · find \\x1b\[2J", head), head
    check_plain(t)
    t.send("\x1b[C")
    assert re.match(r"^ ✗ sub-agent 2 · failed · 1 step · \d+s · look for TODO comments$", text(t.lines[1])) and "[✗ 2: look" in text(t.lines[0])
    t.send("\x1b[C")
    assert re.match(r"^ ✓ sub-agent 1 · done · 1 step · \d+s · compare the parsers in src/parse$", text(t.lines[1]))
    t.send("\x1b[D\x1b[D\x1b[D")
    assert text(t.lines[0]).startswith("[main]│ ") and re.match(r"^ . main · running · \d steps? · \d+s · do it$", text(t.lines[1]))
    t.until("your answer is needed")
    t.send("yay\r")  # no key in here answers it
    assert "allowed" not in t.everything and "your answer is needed" in t.screen and " main · running" in t.screen
    t.send("\t")
    t.until("n no · e no + why")
    t.pump(0.4)
    assert t.screen.count("n no · e no + why") == 1 and "INSERT" not in t.screen, "one prompt owns the keyboard"
    t.send("y")
    t.until("✓ allowed")
    t.until("completed")
    t.pump(0.5)
    t.send("\x0f\x1b[D\x1b[D\x1b[D")
    assert re.match(r"^ ✓ main · done · 2 steps · \d+s · do it$", text(t.lines[1]))


def test_the_header_is_there_without_tabs_and_before_a_task(start):
    t = start("old", "\x0f")
    assert text(t.lines[0]) == " ■ main · waiting for you" and "no outputs yet" in text(t.lines[1])


@pytest.mark.parametrize("width", [40, 80, 120])
def test_tabs_fit_whatever_the_tasks_are_called(width):
    from rich.cells import cell_len

    runs = Runs()
    for i in range(10):
        run = runs.start("sub-agent", ["漢字" * 40, "a\nb\u202e" * 50, "x" * 5000][i % 3])
        run.steps = 123
    screen = Screen(Folds(), runs)
    for _ in range(12):
        row = "".join(s for _, s in tab_names(runs, screen.current, width=width))
        assert cell_len(row) <= width and row.count("[") == 1 and row.isprintable()
        for part in screen.top(width, 24):
            assert cell_len("".join(s for _, s in part)) <= width
        screen.switch(-1)


@needs_bwrap
async def test_real_sub_agents_are_named_after_their_tasks(gate):  # noqa: F811
    kids = Kids(gate)
    await start_subagents(gate, "read the\x1b[2J lexer", "count the tests")
    runs = kids.subs.runs
    names = "".join(s for _, s in tab_names(runs, runs.items[0]))
    assert "✓ 2: count the tests" in names and "[✓ 1: read the\\x1b(2J lexer" in names


# -- what is selected --------------------------------------------------------------------


def selected(t):
    """The one line of the list that is marked, and where the list starts."""
    rule = next(i for i, row in enumerate(t.lines) if text(row) == "─" * COLS)
    rows = [row for row in t.lines[rule + 1:] if marked(row)]
    assert len(rows) == 1 and block(rows[0]), t.screen
    assert [row for row in t.lines[rule + 1:-1] if text(row).startswith(">")] == rows
    return text(rows[0])


def test_the_selected_item_has_a_bar_a_mark_and_its_place_in_the_header(start):
    t = start("view")
    t.until("completed")
    t.pump(0.5)
    t.send("\x0f")
    path = "src/" + "deep/" * 24 + "the_end.py"
    head = "".join("".join(row)[1:-2] for row in t.lines[1:3]).rstrip()
    assert head == f"17 of 17 · Read  {path}", "a long path is there in full"
    assert selected(t).startswith("> ▾ Read  src/deep")
    t.send("ggnn")
    assert text(t.lines[1]) == " 3 of 17 · Bash  ls 3" and selected(t) == "> ▸ Bash  ls 3 · 100 lines"
    t.send("\r")
    t.send("\x1b[6~\x1b[6~")  # deep inside its output
    assert "Bash  ls 3 · 100 lines" not in t.screen and re.match(r"^>   │ row \d\d$", selected(t))
    assert text(t.lines[1]) == " 3 of 17 · Bash  ls 3", "its title stays"
    check_plain(t)
    t.send("\x1b[A")
    assert re.match(r"^>   │ row \d\d$", selected(t))
    assert "q back" in text(t.lines[-1])
