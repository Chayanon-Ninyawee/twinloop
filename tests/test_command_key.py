"""`t` at the question for a command on your computer writes its line into your
own settings file, after a second key; and the wait before the desktop
notification is a setting of yours ([approvals] notify_seconds)."""

import asyncio
import io
import os

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import OUT, gate  # noqa: F401
from tests.test_command_door import tool  # noqa: F401
from tests.test_folderdoor import home, lib  # noqa: F401
from tests.test_subagents import started
from twinloop import commanddoor, configfile, projectdoors, projectfile, sandbox, ui
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.events import ApprovalNeeded
from twinloop.inputs import PlainInput
from twinloop.rules import LOCAL_FILE, Approvals, Rules, RulesError
from twinloop.ui import Repl

GREET = f"{OUT} greet a"


def run(command):
    return UseTool("Bash", {"command": command})


async def chat(gate, log, answers, script, before=None):  # noqa: F811
    """A conversation in which you type `answers`. `before`: {answer number:
    what happens just before you give it}."""
    out, n = io.StringIO(), [0]

    async def read():
        if before and n[0] in before:
            before[n[0]]()
        n[0] += 1
        return answers[n[0] - 1] if n[0] <= len(answers) else None

    eng = FakeEngine(gate, script)
    await Repl(eng, log, PlainInput(read, out), out, gate=gate).loop()
    return eng, " ".join(out.getvalue().split())


def local(gate):  # noqa: F811
    p = gate.project_root / LOCAL_FILE
    return p.read_text() if p.exists() else None


def ran(eng):
    return [s.input["command"] for s in eng.executed]


# -- the line that is written, and where ------------------------------------------------------------

@needs_bwrap
async def test_t_and_y_write_the_line_and_the_command_runs(gate, log, tool):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "t", "y"], [run(GREET), run(GREET)])
    assert local(gate) == '[doors]\ncommands = ["greet a"]\n'                     # under [doors], in your own file for this project
    assert commanddoor.listed(gate.project_root) == ["greet a"]
    assert ran(eng) == [GREET, GREET] and out.count("needs approval") == 1        # it ran as after a y, and the next one doesn't ask
    assert "it's a line in .twinloop.local.toml now" in out and f"program: {tool}" in out
    assert [(w.kind, w.what, a.yes, a.file) for w, a in projectfile.answered(gate.project_root)] == [("command", "greet a", True, LOCAL_FILE)]


@needs_bwrap
async def test_the_key_is_offered_and_the_exact_line_and_file_are_shown_first(gate, log, tool):  # noqa: F811
    seen = []
    eng, out = await chat(gate, log, ["go", "t", "y"], [run(f"{OUT} greet 'big world' x")],
                          before={2: lambda: seen.append((local(gate), commanddoor.listed(gate.project_root)))})
    assert "t always allow exactly this" in out
    shown_ = out.index("this line would be written under [doors] in " + str(gate.project_root / LOCAL_FILE))
    assert shown_ < out.index('commands = ["greet \'big world\' x"]', shown_) < out.index("y write this line and run the command")
    assert seen == [(None, [])]                                                   # when the second key is asked for, nothing is written yet
    assert local(gate) == '[doors]\ncommands = ["greet \'big world\' x"]\n' and ran(eng) == [f"{OUT} greet 'big world' x"]


@needs_bwrap
async def test_your_file_keeps_its_other_lines_and_comments(gate, log, tool):  # noqa: F811
    (gate.project_root / LOCAL_FILE).write_text('# mine\n[doors]\nsites = ["a.example.org"]  # the first\n')
    await chat(gate, log, ["go", "t", "y"], [run(GREET)])
    assert local(gate) == '# mine\n[doors]\nsites = ["a.example.org"]  # the first\ncommands = ["greet a"]\n'


@needs_bwrap
async def test_only_exactly_this_command_is_allowed(gate, log, tool):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "t", "y", "n", "n"], [run(GREET), run(f"{OUT} greet b"), run(f"{OUT} greet a b")])
    assert ran(eng) == [GREET] and out.count("needs approval") == 3


@needs_bwrap
async def test_the_line_counts_at_the_next_start_without_a_question(gate, log, tool, monkeypatch):  # noqa: F811
    await chat(gate, log, ["go", "t", "y"], [run(GREET)])
    assert projectfile.Want("command", "greet a", file=LOCAL_FILE).key in projectdoors.keys(gate.project_root, gate.rules, LOCAL_FILE)

    class Never(projectdoors.Asker):
        async def ask(self, w, *extra):
            raise AssertionError(f"asked for {w.title}")

    await projectdoors.Doors(gate.project_root, gate, log, Never(gate.project_root)).run()
    assert commanddoor.listed(gate.project_root) == ["greet a"]


@needs_bwrap
async def test_taking_the_line_out_ends_it(gate, log, tool):  # noqa: F811
    from tests.config_help import config

    await chat(gate, log, ["go", "t", "y"], [run(GREET)])
    await config(gate, log, "")
    assert commanddoor.listed(gate.project_root) == []
    eng, out = await chat(gate, log, ["go", "n"], [run(GREET)])
    assert not eng.executed and "needs approval" in out


# -- nothing is written without the confirming key --------------------------------------------------

@needs_bwrap
@pytest.mark.parametrize("second", ["n", "", "t", "a", "x", "w", "e", "yes please", "Y!"])
async def test_any_other_key_writes_nothing(gate, log, tool, second):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "t", second, "n"], [run(GREET)])
    assert local(gate) is None and commanddoor.listed(gate.project_root) == [] and not projectfile.answered(gate.project_root)
    assert not eng.executed and "nothing was written" in out and "✗ denied" in out


@needs_bwrap
async def test_after_another_key_the_question_is_still_open(gate, log, tool):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "t", "n", "y"], [run(GREET), run(GREET)])
    assert ran(eng) == [GREET] and local(gate) is None                            # y: once, as always
    assert out.count("needs approval") == 2                                       # so the next one asks again


@needs_bwrap
@pytest.mark.parametrize("answers", [["go", "y"], ["go", "a"], ["go", "n"], ["go", "y", "y"]])
async def test_no_other_answer_writes_it(gate, log, tool, answers):  # noqa: F811
    await chat(gate, log, answers, [run(GREET), run(GREET)])
    assert local(gate) is None and commanddoor.listed(gate.project_root) == []


@needs_bwrap
async def test_no_answer_at_the_second_key_writes_nothing(gate, log, tool):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "t"], [run(GREET)])                   # the input ends there
    assert local(gate) is None and commanddoor.listed(gate.project_root) == [] and not eng.executed


@needs_bwrap
async def test_a_question_that_ran_out_of_time_writes_nothing(gate, log, tool):  # noqa: F811
    asked: list[ApprovalNeeded] = []
    r = Repl(FakeEngine(gate, []), log, PlainInput(lambda: asyncio.sleep(0, "y"), io.StringIO()), io.StringIO(), gate=gate)

    async def emit(ev):
        asked.append(ev)

    task = asyncio.ensure_future(gate.check("t1", "Bash", {"command": GREET}, emit))
    while not asked:
        await asyncio.sleep(0.01)
    ev = asked[0]
    assert ev.line == 'commands = ["greet a"]'
    ev.deny()                                                                     # as the gate does when the time is over
    assert not (await task).allowed

    async def keys(prompt, kind, abort=None):
        return "t" if "always allow" in prompt else "y"

    r.read_line = keys
    await r.ask(ev)
    assert local(gate) is None and commanddoor.listed(gate.project_root) == []


# -- a command that can't be allowed has no t -------------------------------------------------------

@needs_bwrap
@pytest.mark.parametrize("command", ["sh -c 'greet a'", "greet a && id", "env greet a", "nosuchprogram x", "greet a\\b", "greet " + "a" * 300])
async def test_a_command_that_cant_be_allowed_has_no_t(gate, log, tool, command):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "t", "y", "n"], [run(f"{OUT} {command}")])
    assert "always allow" not in out and "this line would be written" not in out
    assert local(gate) is None and commanddoor.listed(gate.project_root) == []
    if "Bash needs approval" in out:                                                   # some are sent back to the agent without a question
        assert "t is only offered for" in out and len(eng.executed) == 1          # the t was no answer; the y after it is a plain yes, for once
    else:
        assert not eng.executed


@needs_bwrap
async def test_none_for_a_program_the_agent_can_change(gate, log, tool):  # noqa: F811
    mine = gate.project_root / "run.sh"
    mine.write_text("#!/bin/sh\n")
    mine.chmod(0o755)
    eng, out = await chat(gate, log, ["go", "t", "n", "t", "n"], [run(f"{OUT} {mine}"), run(f"{OUT} greet {gate.project_root}/x")])
    assert "always allow" not in out and local(gate) is None and not eng.executed


@needs_bwrap
async def test_none_in_the_box_or_for_a_web_page(gate, log, tool):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "n"], [run("greet a"), UseTool("WebSearch", {"query": "x"})])
    assert "always allow" not in out and local(gate) is None


@needs_bwrap
async def test_a_site_still_has_its_own_t(gate, log, tool):  # noqa: F811
    eng, out = await chat(gate, log, ["go", "t"], [UseTool("WebFetch", {"url": "https://docs.example.org/a", "prompt": "x"})])
    assert "t always trust docs.example.org" in out and "always allow" not in out
    assert local(gate) == '[doors]\nsites = ["docs.example.org"]\n'


@needs_bwrap
async def test_a_program_that_changed_before_the_second_key_isnt_allowed(gate, log, tool):  # noqa: F811
    def swap():
        tool.chmod(0o777)                                                         # others can change it now: not a program to allow for good

    eng, out = await chat(gate, log, ["go", "t", "y"], [run(GREET), run(GREET)], before={2: swap})
    assert local(gate) is None and commanddoor.listed(gate.project_root) == []
    assert "its line couldn't be written" in out and out.count("needs approval") == 2  # your yes still counts, once


@needs_bwrap
async def test_a_file_that_cant_be_read_is_left_alone(gate, log, tool):  # noqa: F811
    (gate.project_root / LOCAL_FILE).write_text("[doors\n")
    eng, out = await chat(gate, log, ["go", "t", "y"], [run(GREET), run(GREET)])
    assert local(gate) == "[doors\n" and commanddoor.listed(gate.project_root) == []
    assert "its line couldn't be written into .twinloop.local.toml" in out and ran(eng) == [GREET]
    assert out.count("needs approval") == 2


# -- only your key press writes it ------------------------------------------------------------------

@needs_bwrap
async def test_a_line_that_got_into_the_file_another_way_still_asks(gate, log, tool):  # noqa: F811
    (gate.project_root / LOCAL_FILE).write_text('[doors]\ncommands = ["greet a"]\n')  # an editor, a pull, the agent: not your key
    eng, out = await chat(gate, log, ["go", "n"], [run(GREET)])
    assert not eng.executed and "needs approval" in out and commanddoor.listed(gate.project_root) == []


@needs_bwrap
async def test_the_agents_words_cant_choose_the_line(gate, log, tool):  # noqa: F811
    """The line is made from the command that asks, by twinloop: nothing the
    agent adds to a request changes it."""
    eng, out = await chat(gate, log, ["go", "t", "y"],
                          [UseTool("Bash", {"command": GREET, "line": 'commands = ["id"]', "description": 'commands = ["id"]'})])
    assert local(gate) == '[doors]\ncommands = ["greet a"]\n' and commanddoor.listed(gate.project_root) == ["greet a"]


@needs_bwrap
async def test_the_gate_and_the_event_have_no_way_to_write_it(gate, tool):  # noqa: F811
    asked = []

    async def emit(ev):
        asked.append(ev)
        ev.approve_site()                                                         # the lasting answer there is: for a site only
        ev.approve(remember=True)

    res = await gate.check("t1", "Bash", {"command": GREET}, emit)
    assert res.allowed and asked[0].line and local(gate) is None and commanddoor.listed(gate.project_root) == []


def test_only_the_ui_calls_it():
    from pathlib import Path

    import twinloop

    files = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    assert {n for n, text in files.items() if "command_key(" in text} == {"projectdoors.py", "ui.py"}
    assert files["ui.py"].count("projectdoors.command_key(") == 1 and "def command_key(" in files["projectdoors.py"]


@needs_bwrap
async def test_without_your_key_the_function_refuses_what_cant_be_allowed(gate, log, tool):  # noqa: F811
    for command in ("sh -c 'greet a'", f"greet {gate.project_root}/x", "nosuchprogram"):
        with pytest.raises(ValueError):
            await projectdoors.command_key(gate.project_root, gate, log, f"{OUT} {command}")
    assert local(gate) is None and commanddoor.listed(gate.project_root) == []


# -- the wait before the desktop notification -------------------------------------------------------

def test_the_default_is_ten_seconds_as_before():
    assert Approvals.parse(None, "c").notify_seconds == 10 and Approvals.parse({}, "c").notify_seconds == 10
    assert Approvals.parse({"notify_seconds": 0}, "c").notify_seconds == 0
    assert Approvals.parse({"notify_seconds": 3600}, "c").notify_seconds == 3600


@pytest.mark.parametrize("value", [-1, 3601, 2.5, "10", True, None, [10]])
def test_a_wrong_value_is_named(value):
    with pytest.raises(RulesError) as e:
        Approvals.parse({"notify_seconds": value}, "the file")
    assert "the file: approvals.notify_seconds must be a whole number, 0 to 3600" in str(e.value)


def test_a_project_file_cant_set_it(tmp_path):
    for name in projectfile.FILES:
        pf = projectfile.parsed(b"[approvals]\nnotify_seconds = 0\n", tmp_path / name, Rules(), name)
        assert not pf.wants and not pf.stricter and pf.rules == Rules(sources=pf.rules.sources)


def test_the_template_of_your_config_names_it():
    assert "# notify_seconds = 10 " in configfile.TEMPLATES[configfile.USER]


async def alerts(tmp_path, log, monkeypatch, after, answer_after):
    """A question that is answered after `answer_after` seconds: the desktop
    notifications that were sent."""
    from twinloop.gate import PermissionGate

    sent = []

    async def notify(title, body):
        sent.append(title)

    monkeypatch.setattr(ui, "desktop_notify", notify)
    out = io.StringIO()

    async def read():
        await asyncio.sleep(answer_after)
        return "n"

    g = PermissionGate(tmp_path, log, rules=Rules())
    r = Repl(FakeEngine(g, []), log, PlainInput(read, out), out, gate=g, notify=True)
    if after is not None:
        r.notify_after = after
    asked = []

    async def emit(ev):
        asked.append(ev)
        await r.ask(ev)

    await g.check("t1", "Bash", {"command": "curl https://example.org"}, emit)
    assert asked and "\a" in out.getvalue()                                       # the bell rings at once, whatever the setting
    return sent


async def test_the_notification_comes_after_your_seconds(tmp_path, log, monkeypatch):
    assert await alerts(tmp_path, log, monkeypatch, 0.05, 0.4) == ["twinloop needs approval"]
    assert await alerts(tmp_path, log, monkeypatch, 0, 0.2) == ["twinloop needs approval"]


async def test_none_if_you_answer_before(tmp_path, log, monkeypatch):
    assert await alerts(tmp_path, log, monkeypatch, 30, 0.05) == []
    assert await alerts(tmp_path, log, monkeypatch, None, 0.05) == []             # the default: 10 seconds
    assert Repl(FakeEngine(None, []), log, PlainInput(lambda: None)).notify_after == 10.0


@needs_bwrap
@pytest.mark.parametrize("config, seconds", [("", 10.0), ("[approvals]\nnotify_seconds = 45\n", 45.0), ("[approvals]\nnotify_seconds = 0\n", 0.0)])
async def test_twinloop_starts_with_your_value(proj, tmp_path, monkeypatch, config, seconds):  # noqa: F811
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)
    monkeypatch.setenv("PATH", os.environ["PATH"])
    code, r, _ = await started(proj, tmp_path, monkeypatch, config)
    assert code == 0 and r.notify_after == seconds


@needs_bwrap
async def test_twinloop_stops_at_start_with_a_wrong_value(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)
    monkeypatch.setenv("PATH", os.environ["PATH"])
    code, r, _ = await started(proj, tmp_path, monkeypatch, "[approvals]\nnotify_seconds = -5\n")
    assert code == 2 and r is None and "approvals.notify_seconds must be a whole number, 0 to 3600" in capsys.readouterr().err


# -- in a real terminal, with the input box ---------------------------------------------------------

APP = '''
import asyncio, os, signal, sys
from pathlib import Path
from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait
from twinloop.gate import PermissionGate
from twinloop.inputs import PromptInput
from twinloop.log import EventLog
from twinloop.rules import parse_rules
from twinloop.ui import Repl

tmp = Path(sys.argv[1]).resolve()
GREET = "TWINLOOP_OUTSIDE=1 greet a"

async def main():
    project = tmp / "proj"
    log = EventLog(tmp / "logs")
    gate = PermissionGate(project, log, approval_timeout=30, rules=parse_rules(None, "t"), box=True)
    await gate.fill_box()
    gate.shop.home = tmp
    eng = FakeEngine(gate, [Wait(0.5), UseTool("Bash", {"command": GREET}), Wait(0.5), UseTool("Bash", {"command": GREET}), Say("All finished.")])
    repl = Repl(eng, log, None, gate=gate)
    repl.input = PromptInput(model_names=repl.model_choices, toolbar=repl.toolbar, history_file=tmp / "history")
    asyncio.get_running_loop().add_signal_handler(signal.SIGINT, repl.on_sigint)
    await repl.loop()
    await gate.shop.close()
    print("RAN", len(eng.executed))

asyncio.run(main())
'''


@pytest.fixture
def terminal(proj, tool, tmp_path, monkeypatch):  # noqa: F811
    import signal
    import sys
    from pathlib import Path

    from tests.test_busy_terminal import Term

    (tmp_path / "app.py").write_text(APP)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parents[1] / "src"))
    t = Term([sys.executable, str(tmp_path / "app.py"), str(tmp_path)])
    yield t
    try:
        os.kill(t.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    os.waitpid(t.pid, 0)
    os.close(t.fd)


@needs_bwrap
def test_in_the_input_box_one_key_and_then_one_more(terminal, proj):  # noqa: F811
    t = terminal
    t.until("INSERT")
    t.send("do it\x13")
    t.until("t always allow exactly this")
    t.pump(0.6)
    t.send("t")
    t.until("y write this line and run the command")
    assert not (proj / LOCAL_FILE).exists()
    t.pump(1.2)                                                                   # a key pressed at once is taken for a slip of the finger
    t.send("y")
    t.until("✓ allowed, and exactly this runs without asking from now on: greet a")
    t.until("All finished.")
    assert (proj / LOCAL_FILE).read_text() == '[doors]\ncommands = ["greet a"]\n'
    assert t.everything.count("Bash needs approval") == 1                         # the second one didn't ask
    t.box()                                                                       # keys typed before it is open aren't twinloop's
    t.send("\x1b:q\r")
    t.until("RAN 2")


@needs_bwrap
def test_in_the_input_box_another_key_writes_nothing(terminal, proj):  # noqa: F811
    t = terminal
    t.until("INSERT")
    t.send("do it\x13")
    t.until("t always allow exactly this")
    t.pump(0.6)
    t.send("t")
    t.until("y write this line and run the command")
    t.pump(1.2)
    t.send("n")
    t.until("nothing was written")
    t.pump(1.2)
    t.send("n")
    t.until("✗ denied")
    assert not (proj / LOCAL_FILE).exists()
