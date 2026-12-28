"""Several goals in one command: each begins with a line `:goal`, pasted into
the command line as one text. And the command line that has to hold them."""

import asyncio

from prompt_toolkit.document import Document
from prompt_toolkit.layout.dimension import Dimension

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_busy_input import box, closed, opened  # noqa: F401
from tests.test_goal import bash, make, records
from tests.test_goal_queue import items, states
from twinloop import goalqueue, inputs
from twinloop.inputs import Cmd, CommandLexer, goal_starts

THREE = ":goal make a\n- with care\ncheck: test -e a\n\n:goal make b\ncheck: test -e b\nfreeze: src/\n:goal make c\ncheck: test -e c"
PASTE = "\x1b[200~{}\x1b[201~"

# -- how the text is read ----------------------------------------------------------------


def test_each_line_that_starts_with_the_command_begins_a_goal():
    assert goalqueue.blocks("one\ncheck: x") == ["one\ncheck: x"]
    assert goalqueue.blocks(THREE.removeprefix(":goal ")) == ["make a\n- with care\ncheck: test -e a", "make b\ncheck: test -e b\nfreeze: src/", "make c\ncheck: test -e c"]
    # Only at the start of a line, and only the whole word.
    assert len(goalqueue.blocks("say that :goal x works\n  :goal y\n:goalposts\n:goals\ncheck: x")) == 1
    assert goalqueue.blocks("a\n:goal\n:goal\tb") == ["a", "", "b"]


@needs_bwrap
async def test_one_yes_adds_all_and_the_first_starts(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("touch a b c")], lines=["y"])
    await ui.command(THREE)
    text = out.getvalue()
    assert "3 goals, as twinloop read them:" in text
    for line in ("  1  make a  (2 lines)", "      check: test -e a", "  2  make b", "      frozen: src", "  3  make c", "      frozen: nothing"):
        assert line in text, line
    assert text.index("3 goals, as") < text.index("2 goals wait their turn, as 2 to 3") < text.index("goal reached")
    assert states(gate) == ["passed"] * 3 and "goals finished: 3 of 3 passed" in text
    assert [(i.goal, i.check, i.freeze) for i in items(gate)] == [("make a\n- with care", "test -e a", []), ("make b", "test -e b", ["src"]), ("make c", "test -e c", [])]
    assert [r["goal"] for r in records(log, "queue_add")] == ["make a\n- with care", "make b", "make c"]


@needs_bwrap
async def test_anything_but_y_adds_none(gate, proj, log):  # noqa: F811
    for answer in ("", "n", "a", "yes"):
        ui, out = make(gate, log, [bash("touch a b c")], lines=[answer])
        back = []
        ui.input.put_back_command = back.append
        await ui.command(THREE)
        assert "none was added" in out.getvalue() and items(gate) == [] and ui.engine.history == [], answer
        assert back == [THREE] and records(log, "queue_add") == []


@needs_bwrap
async def test_one_goal_that_cant_be_worked_on_and_none_is_taken(gate, proj, log):  # noqa: F811
    for bad, why in ((":goal make a\ncheck: test -e a\n:goal no check here\n:goal c\ncheck: true", "goal 2 of 3 (no check here): it has no check"),
                     (":goal a\ncheck: true\n:goal continue with it\ncheck: true", "goal 2 of 2 (continue with it check: true): it starts with the command word 'continue'"),
                     (":goal a\ncheck: true\n:goal", "goal 2 of 2 (empty): there is no goal"),
                     (":goal a\ncheck: true\n:goal b\ncheck: TWINLOOP_OUTSIDE=1 true", "goal 2 of 2 (b check: TWINLOOP_OUTSIDE=1 true): the check only runs in the box"),
                     ("\n".join(f":goal g{n}\ncheck: true" for n in range(31)), "these are 31 goals, and at most 30 can be sent at once")):
        ui, out = make(gate, log, [bash("touch a")], lines=["y"])
        back = []
        ui.input.put_back_command = back.append
        await ui.command(bad)
        assert f"none was added: {why}" in out.getvalue(), out.getvalue()
        assert items(gate) == [] and ui.engine.history == [] and back == [bad], "nothing is asked, and the text is yours to correct"


@needs_bwrap
async def test_while_a_goal_runs_they_wait_without_a_question(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("touch n a b c")])  # no line to read: a question would get no answer
    real, did = gate.run_check, []

    async def typed(*a, **kw):
        if not did:
            did.append(1)
            await ui._busy_command(THREE)
        return await real(*a, **kw)

    gate.run_check = typed
    await ui.command(":goal one\ncheck: test -e n")
    text = out.getvalue()
    assert "3 goals, as twinloop read them:" in text and "3 goals wait their turn, as 2 to 4" in text and "y add these" not in text
    assert states(gate) == ["passed"] * 4 and "goals finished: 4 of 4 passed" in text


@needs_bwrap
async def test_after_a_goal_that_stopped_they_wait(gate, proj, log, capsys):  # noqa: F811
    ui, out = make(gate, log, [bash("true")], lines=["y"], rounds=1)
    await ui.command(":goal x\ncheck: false")
    asked = len(ui.engine.history)
    await ui.command(THREE)
    assert "3 goals wait their turn, as 2 to 4" in out.getvalue() and "y add these 3 goals (they wait their turn)" in capsys.readouterr().out
    assert states(gate)[1:] == ["not started"] * 3 and len(ui.engine.history) == asked


async def test_no_box_no_goals(project, log):
    from tests.test_ui import scripted
    from twinloop.engines.fake import FakeEngine, Say
    from twinloop.gate import PermissionGate
    from twinloop.inputs import PlainInput
    from twinloop.rules import parse_rules
    from twinloop.ui import Repl
    import io

    out = io.StringIO()
    gate = PermissionGate(project, log, rules=parse_rules(None, "t"))  # noqa: F811
    ui = Repl(FakeEngine(gate, [Say("hi")]), log, PlainInput(scripted(["y"])), out, gate=gate)
    await ui.command(THREE)
    assert "goals need the box" in out.getvalue() and ui.engine.history == []


# -- the command line ----------------------------------------------------------------------


def test_the_command_line_counts_and_marks_goals_as_the_command_reads_them():
    assert goal_starts(THREE) == 3 == len(goalqueue.blocks(THREE.removeprefix(":goal ")))
    assert goal_starts(":model x\n:goal y") == 0 and goal_starts(":goal a\n :goal b\n:goals") == 1
    line = CommandLexer().lex_document(Document(THREE))
    assert line(0) == [("class:command", ":goal"), ("", " make a")] and line(1) == [("", "- with care")]
    assert line(2) == [("class:command.part", "check:"), ("", " test -e a")]
    assert line(4)[0] == ("class:command", ":goal") and line(6)[0] == ("class:command.part", "freeze:")
    assert CommandLexer().lex_document(Document(":help\ncheck: x"))(1) == [("", "check: x")]  # only in a goal


async def test_a_paste_into_the_command_line_brings_its_own_colon_and_lines(box):  # noqa: F811
    b, pipe = box
    t = await opened(b, "task")
    pipe.send_text("\x1b:")  # Esc, then the command line
    await asyncio.sleep(0.1)
    pipe.send_text(PASTE.format(THREE.replace("\n", "\r\n") + "\r\n"))
    await asyncio.sleep(0.1)
    assert b.cmd.text == THREE, "one colon, the lines as they are, and none at the end"
    assert b._cmd_place() == "line 9 of 9 · 3 goals"
    pipe.send_text("\x1b[5~")  # PgUp
    await asyncio.sleep(0.1)
    assert b._cmd_place() == "line 1 of 9 · 3 goals"
    pipe.send_text("\r")
    assert await asyncio.wait_for(t, 2) == Cmd(THREE)


async def test_a_paste_after_typed_words_is_only_inserted(box):  # noqa: F811
    b, pipe = box
    t = await opened(b, "task")
    pipe.send_text("\x1b:goal ")
    await asyncio.sleep(0.1)
    pipe.send_text(PASTE.format(":x\ncheck: y"))
    await asyncio.sleep(0.1)
    assert b.cmd.text == ":goal :x\ncheck: y" and b._cmd_place() == "line 2 of 2"
    await closed(t)


async def test_a_command_that_wasnt_carried_out_comes_back_in_the_command_line(box):  # noqa: F811
    b, pipe = box
    b.put_back_command(THREE)
    t = await opened(b, "task")
    assert b.cmd.text == THREE and b._cmd_active
    pipe.send_text("\r")
    assert await asyncio.wait_for(t, 2) == Cmd(THREE)


def test_the_command_line_takes_most_of_the_screen(box, monkeypatch):  # noqa: F811
    b, _ = box
    for rows, most in ((50, 40), (24, 14), (16, 10), (8, 3), (5, 3)):
        monkeypatch.setattr(inputs.PromptInput, "_cmd_rows", inputs.PromptInput._cmd_rows)
        monkeypatch.setattr("prompt_toolkit.application.get_app_or_none", lambda rows=rows: type("A", (), {"output": type("O", (), {"get_size": staticmethod(lambda: type("S", (), {"rows": rows})())})()})())
        assert b._cmd_rows() == most, rows
        height = b._cmd_window.height()
        assert isinstance(height, Dimension) and height.max == most and height.min == 1


# -- in a real terminal ---------------------------------------------------------------------


@needs_bwrap
def test_six_pasted_goals_in_a_real_terminal(tmp_path):
    import sys
    from pathlib import Path

    from tests.test_busy_terminal import APP, ROWS, Term

    (tmp_path / "app.py").write_text(APP)
    src = str(Path(__file__).parents[1] / "src")
    t = Term(["/usr/bin/env", f"PYTHONPATH={src}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), "goal"])
    try:
        t.until("INSERT")
        t.send("\x1b:")
        t.until("COMMAND")
        goals = "\n".join(f":goal make file {n}\n" + "".join(f"- point {p} of goal {n}\n" for p in range(1, 9)) + "check: test -e n.txt" for n in range(1, 7))
        t.send(PASTE.format(goals.replace("\n", "\r")))
        t.until("line 60 of 60 · 6 goals")
        screen = t.screen
        assert "PgUp PgDn" in screen and "check: test -e n.txt" in screen and "- point 8 of goal 6" in screen
        assert ":goal make file 1" not in screen and len(screen.splitlines()) <= ROWS, "it scrolls: the end is what you see"
        t.send("\x1b[5~\x1b[5~\x1b[5~\x1b[5~")
        t.until("line 1 of 60 · 6 goals")
        assert ":goal make file 1" in t.screen and "COMMAND" in t.screen
        t.send("\r")
        t.until("y add these 6 goals (the first starts now, the others follow)")
        screen = t.everything
        assert "6 goals at once, 60 lines" in screen and "  6  make file 6  (9 lines)" in screen and "- point 8 of goal 1\n" not in screen
        t.pump(1.5)  # a key right after the question appears counts as a slip
        t.send("y")
        t.until("goals finished: 6 of 6 passed", 60)
    finally:
        t.send("\x03\x03")
        t.pump(0.2)
