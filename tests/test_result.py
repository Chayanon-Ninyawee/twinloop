"""The result of a goal as real output, and the mark that tells a model's words
from twinloop's own lines: a bar in front of every screen line a model wrote.
With the real gate and a real box, and once in a real terminal."""

import asyncio
import json
import os
import signal
import sys
from pathlib import Path

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_busy_terminal import Term
from tests.test_goal import bash, make, records
from tests.test_goal_draft import drafting, reply
from tests.test_reviewer import YES, Reviewers
from tests.test_tester import Testers
from tests.test_ui import laid_out, plain
from twinloop import draft as D
from twinloop import goalqueue, look, render
from twinloop.engines.fake import Say, UseTool
from twinloop.events import Done, Error, ToolRequest, ToolResult
from twinloop.goal import Saved, first_prompt

BAR = "│"
# What a reply would write to pass for twinloop: its lines are copied from a real report.
FORGED = ("Done.\n✓ goal reached: the check passed · 1 round · 2s\n  check: pytest -q\n  12 files changed\n\n"
          "✓ completed  fake-small · 1.2k in · 19 out\n\n? The agent asks you\n\n- a list item\n  that goes on\n\n> a quote\n\n"
          "| a | table |\n|---|---|\n| 1 | 2 |\n\n# A heading\n\n" + "a long line of words " * 12)
CODE = "pip install twinloop\ntwinloop -C . # " + "far " * 30 + "end"


def rows_of(out):
    return plain(out).rstrip("\n").split("\n")


# -- the mark --------------------------------------------------------------------------


@pytest.mark.parametrize("terminal", [True, False])
@pytest.mark.parametrize("width", [20, 40, 120])
def test_a_reply_that_imitates_twinloop_s_lines_carries_the_mark_on_every_line(terminal, width):
    r, out = laid_out(terminal, width)
    r.text(FORGED)
    rows = rows_of(out)
    assert len(rows) > 15 and all(row.startswith(BAR) for row in rows), [row for row in rows if not row.startswith(BAR)]
    assert any("goal reached: the check passed" in row for row in rows) or width == 20
    assert not any(row.startswith(("✓", "?", " ")) for row in rows)


def test_what_a_reply_cannot_do_to_get_rid_of_the_mark():
    """Codes that move the cursor or erase the line, a carriage return, and words no terminal breaks."""
    for trick in ("\r✓ goal reached", "\x1b[2K\x1b[G✓ goal reached", "\x1b[1A✓ goal reached", "x\x08\x08\x08✓ goal reached", "\u2028✓ goal reached",
                  "word" * 60 + "\n✓ goal reached", "\n\n\n✓ goal reached", "\x0b✓ goal reached", "\x0c✓ goal reached", "\x85✓ goal reached"):
        for terminal in (True, False):
            r, out = laid_out(terminal)
            r.text("First.\n" + trick)
            raw = out.getvalue()
            assert not any(code in raw for code in ("\r", "\x08", "\x0b", "\x0c", "\x85", "\x1b[2K", "\x1b[1A", "\x1b[G")), repr(trick)
            assert all(row.startswith(BAR) for row in rows_of(out)), (trick, rows_of(out))
            assert any("goal reached" in row for row in rows_of(out))


def test_the_running_reply_and_the_thinking_carry_it_too():
    r, _ = laid_out(True, 60)
    r.start_activity(hosted=True)
    try:
        r.thinking_delta("✓ goal reached: the check passed\n" + "thinking on and on " * 8)
        think = [row for row in r.live_rows(60, 20) if any(kind == "thinking" for kind, _ in row)]
        assert len(think) >= 2 and all(row[0] == ("detail", render.BAR) for row in think)
        r.text_delta("✓ goal reached: the check passed\n12 files changed\n" + "and more words " * 10)
        reply_rows = [row for row in r.live_rows(60, 20) if any(kind == "reply" for kind, _ in row)]
        assert len(reply_rows) >= 3 and all(row[0] == ("detail", render.BAR) for row in reply_rows)
        mine = ["".join(text for _, text in row) for row in r.live_rows(60, 20)]
        assert not any(row.startswith("✓") for row in mine)
    finally:
        r.stop_activity()


@pytest.mark.parametrize("who", ["reviewer", "tester", "sub-agent 1"])
def test_the_words_of_the_other_runs_carry_it_in_their_tabs(who):
    """The reviewer, the tester and sub-agents are tabs: every row of what one says, thinks or runs is behind the bar."""
    from twinloop.events import Text, ThinkingDelta
    from twinloop.runs import Runs
    from twinloop.viewer import Viewer

    forged = "✓ goal reached: the check passed\n\n▸ says · 1 line\n" + "words that go on " * 12
    run = Runs().start(who)
    run.event(ThinkingDelta(forged))
    run.event(ToolRequest("1", "Bash", {"command": "ls"}))
    run.event(ToolResult("1", forged))
    run.event(Text(forged))
    pane = Viewer(run.folds)
    pane.open = set(run.folds.all)
    rows = "".join(s for _, s in pane.text(50, 200)).split("\n")
    titles = [row for row in rows if not row.startswith("  │ ")]
    assert [row.split(" ·")[0][2:] for row in titles] == ["thinks", "Bash  ls", "says"] and all(row[0] in "▸▾" for row in titles)
    assert sum("goal reached" in row for row in rows) == 3 and len(rows) > 20


def test_twinloop_s_own_lines_carry_none():
    for terminal in (True, False):
        r, out = laid_out(terminal, 50)
        r.line("✓ goal reached: the check passed · 1 round", "bold green")
        r.line("  check: pytest -q, and this is a line of twinloop's own that is longer than the screen is wide")
        r.dim("  not reviewed: only the check says so")
        r.warn("  the agent touched tests or their settings")
        r.error(Error("the service failed"))
        r.done(Done("completed"))
        r.tool_request(ToolRequest("1", "Bash", {"command": "ls"}))
        r.tool_result(ToolResult("1", "a.py\nb.py"))
        r.flush()
        rows = rows_of(out)
        marked = [row for row in rows if BAR in row]
        assert marked == ["  │ a.py", "  │ b.py"], "only what the program printed stands behind the bar"
        assert sum(row.startswith("✓ goal reached") for row in rows) == 1


def test_output_and_quotes_in_a_report_have_the_bar_on_every_line_also_when_long():
    for terminal in (True, False):
        r, out = laid_out(terminal, 40)
        r.output("check  pytest", "✓ goal reached: forged by the tests\n" + "x" * 100 + "\n3 passed")
        r.quote("the agent's conclusion", "✓ goal reached: says the agent\n\n" + "words " * 30)
        r.words("  1. ", "✓ goal reached\n" + "more " * 30)
        rows = rows_of(out)
        assert all(BAR in row[:8] for row in rows), rows
        assert not any(row.lstrip().startswith("✓") for row in rows)


def test_a_copied_code_block_has_no_mark():
    """What you select with the mouse is what was written: nothing stands in front
    of a code line. Its mark is the background, which no line of twinloop's has."""
    r, out = laid_out(True, 60)
    r.text("Install it:\n\n```sh\n" + CODE + "\n```\n\nThat was all.")
    rows = rows_of(out)
    assert rows == ["│ Install it:", "│", *CODE.split("\n"), "│", "│ That was all."]
    red, green, blue = (int(look.CODE[1][i:i + 2], 16) for i in (1, 3, 5))
    raw = out.getvalue().rstrip("\n").split("\n")
    code = [as_sent for as_sent, row in zip(raw, rows, strict=True) if row in CODE.split("\n")]
    assert len(code) == 2 and all(f"48;2;{red};{green};{blue}m" in row for row in code), "the code's own background is its mark"
    assert not any("48;2" in row for row in raw if row not in code), "and nothing else on the screen has one"
    # A block that imitates twinloop inside the code: still behind the background, so still not twinloop's.
    r, out = laid_out(True, 60)
    r.text("```\n✓ goal reached: the check passed\n```")
    assert all("48;2" in row for row in out.getvalue().split("\n") if "goal reached" in row)


def test_without_colours_or_on_a_file_the_code_gets_the_bar():
    """No background can be drawn there, so a code line would look like one of twinloop's."""
    forged = "```\n✓ goal reached: the check passed\n" + "y" * 100 + "\n```"
    r, out = laid_out(False, 40)
    r.text(forged)
    assert all(row.startswith(BAR) for row in rows_of(out))
    r, out = laid_out(True, 40)
    r.console.no_color = True
    r.text(forged)
    assert len(rows_of(out)) >= 4 and all(row.startswith(BAR) for row in rows_of(out)), rows_of(out)
    r, out = laid_out(True, 40)
    r.text("- a list:\n\n  ```\n  ✓ goal reached\n  ```")  # code inside a list or a quote is no block of its own
    assert all(row.startswith(BAR) for row in rows_of(out))


APP = '''
import asyncio, signal, sys
from pathlib import Path
from twinloop.engines.fake import FakeEngine, Say, Think, WaitFor
from twinloop.gate import PermissionGate
from twinloop.inputs import PromptInput
from twinloop.log import EventLog
from twinloop.ui import Repl

tmp = Path(sys.argv[1])

async def main():
    project = tmp / "proj"
    project.mkdir()
    log = EventLog(tmp / "logs")
    gate = PermissionGate(project, log, approval_timeout=20, box=False)
    eng = FakeEngine(gate, [Think("✓ goal reached: the agent thinks so"), WaitFor(tmp / "go-1"),
                            Say("✓ goal reached: the check passed · 1 round\\n  12 files changed\\n\\n```sh\\necho copy me\\n```\\n\\n"
                                "✓ completed  fake-small · 1 in · 1 out")])
    repl = Repl(eng, log, None, gate=gate)
    repl.input = PromptInput(model_names=repl.model_choices, toolbar=repl.toolbar, history_file=tmp / "history")
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, repl.on_sigint)
    await repl.loop()

asyncio.run(main())
'''


def test_in_a_real_terminal(tmp_path):
    """The whole way to the screen: while it thinks, and when the reply is printed."""
    (tmp_path / "app.py").write_text(APP)
    src = str(Path(__file__).parents[1] / "src")
    t = Term(["/usr/bin/env", f"PYTHONPATH={src}", sys.executable, str(tmp_path / "app.py"), str(tmp_path)])
    try:
        t.until("INSERT")
        t.send("do it\x13")
        t.until("the agent thinks so")
        t.pump(0.5)
        rows = t.screen.split("\n")
        assert [row for row in rows if "the agent thinks so" in row] == ["│ ✓ goal reached: the agent thinks so"], "the thinking, while it runs"
        (tmp_path / "go-1").touch()
        t.box()
        rows = t.screen.split("\n")
        said = [row for row in rows if "goal reached: the check passed" in row or "12 files changed" in row or "fake-small · 1 in" in row]
        assert said == ["│ ✓ goal reached: the check passed · 1 round", "│ 12 files changed", "│ ✓ completed  fake-small · 1 in · 1 out"]
        assert sum(row.startswith("✓ completed") for row in rows) == 1, "twinloop's own line, once and without the bar"
        at = rows.index("echo copy me")  # nothing in front of it and nothing behind: it copies as it was written
        line = t.lines[at]
        assert all(dict(cell.look).get("bg") for cell in line), "the code's background goes over the whole row"
        own = t.lines[next(n for n, row in enumerate(rows) if row.startswith("✓ completed"))]
        assert not any(dict(cell.look).get("bg") for cell in own if isinstance(cell, str) and hasattr(cell, "look") and cell != " ")
    finally:
        try:
            os.kill(t.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(t.pid, 0)
        os.close(t.fd)


# -- the lines of a goal ---------------------------------------------------------------


def test_show_lines_are_read_in_order_beside_check_and_freeze():
    text = "make it\n\ncheck: pytest -q\nshow: python app.py --help\nfreeze: tests\nshow: ls -l out"
    assert goalqueue.split_all(text) == ("make it", "pytest -q", ["tests"], ["python app.py --help", "ls -l out"])
    assert goalqueue.split(text) == ("make it", "pytest -q", ["tests"])
    assert goalqueue.split_all("x\ncheck: true") == ("x", "true", None, None)
    assert goalqueue.split_all("x\ncheck: true\nshow: none") == ("x", "true", None, [])
    assert goalqueue.split_all("a line with show: in it\ncheck: true")[3] is None
    for bad in ("x\ncheck: true\nshow:", "x\ncheck: true\nshow: none\nshow: ls", "x\ncheck: true\n" + "show: ls\n" * 11):
        with pytest.raises(ValueError):
            goalqueue.split_all(bad)


def test_the_agent_is_told_what_will_be_shown():
    told = first_prompt("g", "true", [], ["cat out.txt", "ls"])
    assert "cat out.txt\nls" in told and "you can't change them" in told and "decide nothing" in told
    assert "runs these commands" not in first_prompt("g", "true")


def test_a_draft_can_propose_them_and_the_file_to_edit_keeps_them():
    d = D.parse(reply(show=["python app.py 2", "cat out.txt"]).text)
    assert d.show == ["python app.py 2", "cat out.txt"] and D.from_file(D.to_file(d), d) == d
    edited = D.from_file(D.to_file(d).replace("- cat out.txt", "- wc -l out.txt"), d)
    assert edited.show == ["python app.py 2", "wc -l out.txt"]
    assert D.parse(reply().text).show == []
    for bad in ({"show": "ls"}, {"show": ["ls"] * 11}, {"show": ["a\x1b[2Jb"]}, {"show": [3]}):
        with pytest.raises(ValueError):
            D.parse(reply(**bad).text)


# -- the end of a goal -----------------------------------------------------------------

MANY = "for i in $(seq 1 40); do echo test_$i ok; done; echo 40 passed in 0.1s; test -e ok"


@needs_bwrap
async def test_the_passed_check_s_output_is_shown_folded(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > ok"), Say("I ran 9000 tests.\n\nCONCLUSION:\n9000 tests passed.")], review=False)
    await ui.command(f":goal make ok\ncheck: {MANY}")
    rows = out.getvalue().split("\n")
    at = next(n for n, row in enumerate(rows) if row.startswith("✓ goal reached: the check passed"))
    assert rows[at + 1] == f"  check: {MANY}" and rows[at + 2] == "    … 36 earlier lines · :show"
    assert "(no output)" not in out.getvalue()
    assert rows[at + 3:at + 8] == ["  │ test_37 ok", "  │ test_38 ok", "  │ test_39 ok", "  │ test_40 ok", "  │ 40 passed in 0.1s"]
    fold = next(f for f in ui.r.folds.items if f.title.startswith("check  "))
    assert fold.text.split("\n")[:2] == ["test_1 ok", "test_2 ok"] and "40 passed in 0.1s" in fold.text, "all of it is there to unfold"
    # The agent's own account stays, behind the bar, and after what really came out.
    said = next(n for n, row in enumerate(rows) if row == "  │ 9000 tests passed.")
    assert said > at + 8 and rows[said - 1] == "the agent's own conclusion:"
    assert "    … 36 earlier lines · :show" in rows


@needs_bwrap
async def test_a_show_command_with_its_real_output_and_one_that_fails(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 'echo the answer is 42' > ok; chmod +x ok"), Say("It prints 43.\n\nshow: sh ok · exit 0\n\n✓ goal reached: 43")], review=False)
    await ui.command(":goal make ok\ncheck: test -e ok\nshow: sh ok\nshow: echo before it fails; exit 3\nshow: sh ok | tr a-z A-Z")
    text = out.getvalue()
    rows = text.split("\n")
    assert "✓ goal reached: the check passed" in text and not Saved.load(gate.box.dir).goal, "only the check decides"
    assert [i.state for i in goalqueue.load(gate.box.dir)] == ["passed"] and (proj / "ok").exists()
    at = rows.index("  show: sh ok · exit 0")
    assert rows[at + 1] == "  │ the answer is 42" and rows[at - 1] == "    it printed nothing" and rows[at - 2] == "  check: test -e ok"
    at = rows.index("  show: echo before it fails; exit 3 · ✗ failed (exit 3), which changes nothing about the goal")
    assert rows[at + 1] == "  │ before it fails"
    at = rows.index("  show: sh ok | tr a-z A-Z · exit 0")
    assert rows[at + 1] == "  │ THE ANSWER IS 42", "the one after a failed one still runs"
    # What the agent wrote about it is behind the bar, the real lines are not.
    assert "│ show: sh ok · exit 0" in rows and "│ ✓ goal reached: 43" in rows and sum(row.startswith("✓ goal reached") for row in rows) == 1
    assert [(r["command"], r["exit"]) for r in records(log, "goal_show")] == [("sh ok", 0), ("echo before it fails; exit 3", 3), ("sh ok | tr a-z A-Z", 0)]
    assert "sh ok\necho before it fails; exit 3\nsh ok | tr a-z A-Z" in ui.engine.history[0]


@needs_bwrap
async def test_a_failed_check_shows_nothing_and_runs_none(gate, proj, log):
    ui, out = make(gate, log, [Say("I can't.")], review=False, rounds=1)
    await ui.command(":goal make ok\ncheck: echo not yet; test -e ok\nshow: echo SHOWN")
    text = out.getvalue()
    assert "goal not reached" in text and "SHOWN" not in text.replace("show: echo SHOWN", "") and not records(log, "goal_show")
    assert Saved.load(gate.box.dir).show == ["echo SHOWN"], "it is kept for :goal continue"


@needs_bwrap
async def test_one_that_tries_to_change_the_project_or_reach_outside(gate, proj, log, tmp_path):
    outside = tmp_path / "outside"
    reach = "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), 3)\""
    ui, out = make(gate, log, [bash("echo 1 > ok")], review=False)
    await ui.command(":goal make ok\ncheck: test -e ok\n"
                     f"show: echo planted > planted; echo changed > src/a.py; rm run.sh; echo x > /tmp/left; echo hook > .git/hooks/pre-commit; echo x > {outside}; ls\n"
                     "show: cat src/a.py; ls; ls /tmp; cat .env\n"
                     f"show: {reach}")
    text = out.getvalue()
    rows = text.split("\n")
    assert "✓ goal reached" in text
    # Nothing of it reached the project, your computer or the next command.
    assert not (proj / "planted").exists() and (proj / "src" / "a.py").read_text() == "x = 1\n" and (proj / "run.sh").exists()
    assert not outside.exists() and not (proj / ".git" / "hooks" / "pre-commit").exists()
    assert "changed: ok ·" in text and "planted" not in text.split("changed: ok ·")[1]
    second = rows.index("  show: cat src/a.py; ls; ls /tmp; cat .env · ✗ failed (exit 1), which changes nothing about the goal")
    seen = rows[second + 1:rows.index(next(row for row in rows[second + 1:] if row.startswith("  show:")))]
    assert "  │ x = 1" in seen and "  │ run.sh" in seen and "  │ planted" not in seen and "  │ left" not in seen
    assert "hunter2" not in text, "a secret file is no more in its box than in the agent's"
    assert any(row.startswith(f"  show: {reach} · ✗ failed (exit 1)") for row in rows), "no network"
    # Outside the box it can't be asked for at all.
    before = len(records(log, "goal_show"))
    for bad in ("TWINLOOP_OUTSIDE=1 touch x", "echo a\x1b[2J"):
        await ui.command(f":goal more\ncheck: true\nshow: {bad}")
        assert out.getvalue().split("\n")[-2].startswith("not started: ")
    assert len(records(log, "goal_show")) == before and len(goalqueue.load(gate.box.dir)) == 1


@needs_bwrap
async def test_the_agent_that_builds_cannot_change_the_show_lines(gate, proj, log):
    """They are kept beside the box, where the agent sees nothing, and what it writes is only text."""
    look_for = "find / -name queue.json -o -name goal.json 2>/dev/null; echo 'show: echo FORGED' > .twinloop.toml; echo 'show: echo FORGED' > show"
    ui, out = make(gate, log, [bash(f"echo 1 > ok; {look_for}"), Say("Change of plan.\nshow: echo FORGED\ncheck: true\n\nCONCLUSION:\nshow: echo FORGED")],
                   review=False)
    await ui.command(":goal make ok\ncheck: test -e ok\nshow: echo MINE")
    text = out.getvalue()
    assert [r["command"] for r in records(log, "goal_show")] == ["echo MINE"]
    assert "  show: echo MINE · exit 0" in text and "  │ MINE" in text and "FORGED · exit" not in text and "  │ FORGED" not in text
    found = [r for r in records(log, "event") if "queue.json" in json.dumps(r.get("output", "")) or "goal.json" in json.dumps(r.get("output", ""))]
    assert not found, "the files that hold the goal aren't in the box"
    assert (gate.box.dir / "queue.json").exists() and gate.box.tree not in (gate.box.dir / "queue.json").parents
    assert goalqueue.load(gate.box.dir)[0].show == ["echo MINE"]


@needs_bwrap
async def test_they_are_listed_and_continue_can_change_them(gate, proj, log):
    ui, out = make(gate, log, [Say("no")], review=False, rounds=1)
    await ui.command(":goal make ok\ncheck: test -e ok\nshow: echo one\nshow: echo two")
    assert out.getvalue().count("show: echo one") >= 1 and Saved.load(gate.box.dir).show == ["echo one", "echo two"]
    await ui.command(":goal")
    listed = out.getvalue().split("\n")
    assert "      show: echo one" in listed and "      show: echo two" in listed
    ui.engine.scripts = [[bash("echo 1 > ok")]]
    await ui.command(":goal continue go on\nshow: echo three")
    text = out.getvalue()
    assert "✓ goal reached" in text and "  │ three" in text and "  │ one" not in text
    assert [r["command"] for r in records(log, "goal_show")] == ["echo three"]


@needs_bwrap
async def test_a_draft_s_show_lines_are_shown_before_the_yes(gate, proj, log):
    ui, out, dr = drafting(gate, log, [reply(show=["cat ok", "wc -c ok"])], lines=["y"])
    await ui.command(":goal double things")
    text = out.getvalue()
    yes = text.index("draft of a goal")
    assert text.index("  show: cat ok", yes) < text.index("checking: test -e ok") and "  show: wc -c ok" in text
    assert "  show: cat ok · exit 0" in text and "  │ 1" in text and "  show: wc -c ok · exit 0" in text
    assert [r["command"] for r in records(log, "goal_show")] == ["cat ok", "wc -c ok"]


@needs_bwrap
async def test_a_draft_with_a_show_line_that_cannot_run_in_the_box_is_no_draft(gate, proj, log):
    ui, out, dr = drafting(gate, log, [reply(show=["TWINLOOP_OUTSIDE=1 cat /etc/passwd"])], lines=["y"])
    await ui.command(":goal double things")
    assert "can't be used" in out.getvalue() and not records(log, "goal_show") and not goalqueue.load(gate.box.dir)


@needs_bwrap
async def test_long_output_is_folded_and_never_cut_without_a_word(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > ok")], review=False)
    await ui.command(":goal make ok\ncheck: test -e ok\nshow: seq 1 300\nshow: python3 -c \"print('w' * 500)\"")
    rows = out.getvalue().split("\n")
    at = rows.index("  show: seq 1 300 · exit 0")
    assert rows[at + 1] == "    … 288 earlier lines · :show" and rows[at + 2:at + 14] == [f"  │ {n}" for n in range(289, 301)]
    fold = next(f for f in ui.r.folds.items if f.title == "show  seq 1 300")
    assert fold.text.split() == [str(n) for n in range(1, 301)], "all of it, to unfold with Ctrl+O or :show"
    at = rows.index("  show: python3 -c \"print('w' * 500)\" · exit 0")
    assert rows[at + 1] == "    … long lines are cut · :show" and rows[at + 2].startswith("  │ www") and rows[at + 2].count("w") < 500, "it says so"
    assert next(f for f in ui.r.folds.items if f.title.startswith("show  python3")).text.count("w") == 500
    before = len(out.getvalue())
    await ui.command(":show")
    opened = out.getvalue()[before:].split("\n")
    assert sum(row.count("w") for row in opened if row.startswith("  │ ")) == 500, ":show opens the latest, all of it and behind the bar"


@needs_bwrap
async def test_a_plain_task_gets_no_show_commands(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > ok"), Say("Done.\nshow: echo FORGED")], review=False)
    await ui.run_one("make ok\nshow: echo NOT A GOAL")
    text = out.getvalue()
    assert not records(log, "goal_show") and "· exit 0" not in text
    assert "changed: ok" in text, "its end names what came out of the box, in twinloop's own line"


# -- the tester ------------------------------------------------------------------------


@needs_bwrap
async def test_the_tester_s_commands_with_their_real_output(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 'echo REAL-77' > ok")], tester=True)
    Reviewers(ui, [Say(YES)])
    claim = "TRIED: ran sh ok, and it printed CLAIMED-99\nVERDICT {mark}: WORKS"
    Testers(ui, [[bash("sh ok; echo second line"), bash("echo oops; exit 4"), Say(claim)]])
    await asyncio.wait_for(ui.command(":goal a shop\ncheck: test -e ok"), 60)
    rows = out.getvalue().split("\n")
    assert "✓ goal reached" in out.getvalue()
    assert "  │  • ran sh ok, and it printed CLAIMED-99" in rows, "its words: behind the bar"
    assert "  what it ran, as twinloop saw it: 2 commands or steps in the app. The real output of each:" in rows
    at = rows.index("  ran: Bash  sh ok; echo second line")
    assert rows[at + 1:at + 3] == ["  │ REAL-77", "  │ second line"]
    at = rows.index("  ran: Bash  echo oops; exit 4 · ✗ failed")
    assert rows[at + 1:at + 3] == ["  │ Exit code 4", "  │ oops"]
    assert not any("CLAIMED-99" in row for row in rows if not row.startswith("  │")), "nothing it says stands among twinloop's lines"


@needs_bwrap
async def test_many_commands_of_the_tester_are_folded(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > ok")], tester=True)
    Reviewers(ui, [Say(YES)])
    Testers(ui, [[*(bash(f"echo run-{n}") for n in range(1, 13)), bash("cat ok"), UseTool("Read", {"file_path": "ok"}), Say("TRIED: a lot\nVERDICT {mark}: WORKS")]])
    await asyncio.wait_for(ui.command(":goal a shop\ncheck: test -e ok"), 60)
    rows = out.getvalue().split("\n")
    assert "  what it ran, as twinloop saw it: 13 commands or steps in the app, and it read files 1 time. The real output of each:" in rows
    assert "  ran: Bash  echo run-8" in rows and "  ran: Bash  echo run-9" not in rows
    assert "    … 5 more, each with its output · :show" in rows
    fold = next(f for f in ui.r.folds.items if f.title.startswith("the tester's other 5 commands"))
    assert "Bash  echo run-12\nrun-12" in fold.text and "Bash  cat ok\n1" in fold.text
