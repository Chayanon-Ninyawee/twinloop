"""`:restart` (restart.py): twinloop ends as `:exit` ends it and starts again
with the same options, in the same conversation. When it's refused, exactly
what would be started (the test process is never really replaced), that the
agent can't put its own program there, and that nothing on disk changes."""

import asyncio
import hashlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make as make_goals
from tests.test_goal_queue import add, again, items
from tests.test_ui import scripted
from twinloop import cli, restart, sandbox
from twinloop.engines.fake import FakeEngine, Say, UseTool
from twinloop.gate import PermissionGate
from twinloop.goal import Saved
from twinloop.inputs import COMMANDS, PlainInput, PromptInput
from twinloop.pictures import Picture
from twinloop.ui import Repl

OPTIONS = ["--max-steps", "50", "--model", "small", "--approval-timeout", "30"]


def program(folder, text="#!/bin/sh\nexit 0\n", name="twinloop"):
    """A stand-in for the installed twinloop: its help works, and that's all."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text)
    path.chmod(0o755)
    return path


class Box(PlainInput):
    """Plain input with a box that can hold unsent text."""

    text = ""

    def draft(self):
        return self.text


@pytest.fixture(autouse=True)
def as_started(tmp_path, monkeypatch):
    """twinloop was started as tmp/bin/twinloop, and nothing is planned. What
    would replace the process is only written down: (program, words, environment)."""
    took_over = []
    env = dict(os.environ)  # cli.main() puts the environment of the start back
    monkeypatch.setattr(restart, "PROGRAM", str(program(tmp_path / "bin")))
    monkeypatch.setattr(restart, "ENV", {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "KEPT": "yes"})
    monkeypatch.setattr(restart, "CAME_BACK", False)
    monkeypatch.setattr(restart, "_PLAN", None)
    monkeypatch.setattr(restart, "_exec", lambda *a: took_over.append(a))
    yield took_over
    os.environ.clear()
    os.environ.update(env)


def make(project, log, lines=(), script=(), started=OPTIONS):
    out = io.StringIO()
    g = PermissionGate(project, log, approval_timeout=5)
    eng = FakeEngine(g, list(script) or [Say("ok")])
    r = Repl(eng, log, Box(scripted(list(lines)), out), out, gate=g)
    if started is not None:
        r.started = tuple(restart.options(cli.parse_args(["-C", str(project), *started])))
    return r, out


def said(out):
    text = out.getvalue()
    out.seek(0)
    out.truncate()
    return text


# -- when it's refused -----------------------------------------------------------------


async def refused(r, out, why, busy=False):
    """It says why, plans nothing and doesn't end twinloop."""
    if busy:
        await r._busy_command(":restart")
    else:
        assert await r.command(":restart") is True, "twinloop goes on"
    text = said(out)
    assert ":restart: not now, " in text and why in text, text
    assert restart.planned() is None and restart.go() is None


async def test_not_while_a_task_runs(project, log):
    r, out = make(project, log)
    r.running = True
    await refused(r, out, "a task is running", busy=True)
    await refused(r, out, "a task is running")
    r.running, r._run_proc = False, object()
    await refused(r, out, "a command of yours is running")


async def test_not_while_a_real_task_runs(project, log):
    """As typed into the box while the agent works."""
    from twinloop.engines.fake import Wait

    r, out = make(project, log, script=[Wait(30)])
    task = asyncio.create_task(r.run_one("work"))
    async with asyncio.timeout(20):
        while not r.running:
            await asyncio.sleep(0.01)
        await refused(r, out, "a task is running", busy=True)
        r.on_sigint()
        await task


async def test_not_while_a_goal_runs(project, log):
    r, out = make(project, log)
    r.goal = object()
    await refused(r, out, "a goal is being worked on", busy=True)
    await refused(r, out, "a goal is being worked on")
    r.goal, r.queue_run = None, object()
    await refused(r, out, "the goals are being worked on", busy=True)
    await refused(r, out, "the goals are being worked on")


async def test_not_while_an_approval_waits(project, log):
    """A real one: the agent wants to write a file, and you type :restart instead of an answer."""
    seen = []

    async def readline():
        if not seen:
            seen.append(r._asked)
            await r._busy_command(":restart")
            seen.append(said(out))
        return "n\n"

    out = io.StringIO()
    g = PermissionGate(project, log, approval_timeout=5)
    r = Repl(FakeEngine(g, [UseTool("Write", {"file_path": "new.txt", "content": "x"}), Say("ok")]), log, Box(readline, out), out, gate=g)
    r.started = ("-C", str(project))
    await r.run_one("write it")
    assert seen[0] == "an approval" and ":restart: not now, an approval waits for your answer" in seen[1], seen
    assert restart.planned() is None and not (project / "new.txt").exists() and r._asked == ""


async def test_not_while_a_question_waits(project, log):
    r, out = make(project, log)
    r._asked = "a question"
    await refused(r, out, "a question waits for your answer", busy=True)
    r._asked, r._answering = "", 1  # one of twinloop's own questions is on the screen
    await refused(r, out, "waits for your answer")


async def test_not_while_you_write_a_message(project, log):
    r, out = make(project, log)
    r.input.text = "half a thought"
    await refused(r, out, "the message you're writing would be lost")
    r.input.text = "  \n"
    r._queue = [("1", "sent while it ran")]
    await refused(r, out, "the message you're writing would be lost")
    r._queue = []
    r.attached = [Picture("a.png", "image/png", 1, 1, b"x")]
    await refused(r, out, "for your next message would be lost")
    r.attached = []
    r.drops.next = [object()]
    await refused(r, out, "the files you dragged in")
    r.drops.next = []
    r._run_given = object()
    await refused(r, out, "the output of :run!")
    r._run_given = None
    assert await r.command(":restart") is False and restart.planned() is not None  # and now it goes


def test_the_real_box_says_what_is_unsent(tmp_path):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.document import Document
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        b = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "history")
        assert b.draft() == ""
        b._draft = Document("not sent yet")  # as kept when a command leaves the box
        assert b.draft() == "not sent yet" and b.draft() == "not sent yet", "looking doesn't take it"


async def test_it_takes_no_words(project, log):
    r, out = make(project, log)
    assert await r.command(":restart now") is True
    assert "usage: :restart" in said(out) and restart.planned() is None


async def test_not_when_twinloop_was_not_started_as_a_program(project, log, monkeypatch):
    r, out = make(project, log, started=None)  # no CLI set it up
    assert await r.command(":restart") is True
    assert "doesn't know how it was started" in said(out) and restart.planned() is None
    r, out = make(project, log)
    monkeypatch.setattr(restart, "PROGRAM", None)  # e.g. a name that was on no PATH
    assert await r.command(":restart") is True
    assert "doesn't know which program it was started as" in said(out) and restart.planned() is None


# -- what would be started ---------------------------------------------------------------


async def test_the_exact_program_and_options(project, log, tmp_path, as_started):
    r, out = make(project, log)
    await r.run_one("hello")
    cid = r.engine.conversation_id
    assert cid and await r.command(":restart") is False, "the loop ends, as after :exit"
    plan = restart.planned()
    want = [str(tmp_path / "bin/twinloop"), "-C", str(project.resolve()), "--max-steps=50", "--approval-timeout=30.0", "--model=small", f"--resume={cid}"]
    assert plan.argv == want
    assert as_started == [], "nothing is replaced before everything is closed"
    assert [json.loads(x) for x in log.path.read_text().splitlines()][-1]["options"] == want[1:]
    assert restart.go() is not None  # only the stand-in comes back
    assert as_started == [(want[0], want, {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "KEPT": "yes", "TWINLOOP_RESTARTED": "1"})]
    assert restart.planned() is None and restart.go() is None and len(as_started) == 1, "once"


@pytest.mark.parametrize("given,want", [
    ([], ["--max-steps=200"]),
    (["--no-box", "--engine", "fake", "--max-turns", "7"], ["--engine=fake", "--max-steps=200", "--max-turns=7", "--no-box"]),
    (["--box", "--model", "-odd"], None),  # argparse takes no such model: nothing to keep
    (["--box", "--model=-odd"], ["--max-steps=200", "--box", "--model=-odd"]),
    (["-c", "fix", "the", "bug"], ["--max-steps=200"]),          # not the task, and not "the last conversation"
    (["--resume", "old-one"], ["--max-steps=200"]),             # the conversation is the one you're in
])
def test_the_same_options(project, given, want):
    if want is None:
        with pytest.raises(SystemExit):
            cli.parse_args(given)
        return
    words = restart.options(cli.parse_args(["-C", str(project), *given]))
    assert words == ["-C", str(project.resolve()), *want]
    back = cli.parse_args(words)  # and they mean the same when read again
    first = cli.parse_args(["-C", str(project), *given])
    for name in ("engine", "max_steps", "max_turns", "approval_timeout", "no_box", "box", "model"):
        assert getattr(back, name) == getattr(first, name), name
    assert back.project == project.resolve() and not back.task and not back.cont and back.resume is None


def test_a_project_given_as_a_relative_path(project, monkeypatch):
    monkeypatch.chdir(project.parent)
    assert restart.options(cli.parse_args(["-C", project.name]))[:2] == ["-C", str(project.resolve())]
    monkeypatch.chdir(project)
    assert restart.options(cli.parse_args([]))[:2] == ["-C", str(project.resolve())]


async def test_a_new_conversation_stays_new(project, log):
    r, out = make(project, log)
    assert await r.command(":restart") is False
    assert not any("resume" in w or "continue" in w for w in restart.planned().options)
    assert restart.line(None, 0, False) == "twinloop was restarted · no conversation was begun, so this is a new one"


def test_the_program_is_found_once_and_never_again(tmp_path, monkeypatch):
    first, second = program(tmp_path / "first"), program(tmp_path / "second")
    monkeypatch.setenv("PATH", f"{first.parent}:/usr/bin")
    monkeypatch.setenv("TWINLOOP_RESTARTED", "1")
    restart.at_start("twinloop")
    assert restart.PROGRAM == str(first) and restart.CAME_BACK and "TWINLOOP_RESTARTED" not in os.environ
    assert "TWINLOOP_RESTARTED" not in restart.ENV and restart.ENV["PATH"] == f"{first.parent}:/usr/bin"
    monkeypatch.setenv("PATH", f"{second.parent}:/usr/bin")  # as cli.amain changes it, or anything else
    assert restart.PROGRAM == str(first)
    monkeypatch.chdir(tmp_path)
    restart.at_start("second/twinloop")  # started by a relative path: where that was then
    monkeypatch.chdir(tmp_path / "first")
    assert restart.PROGRAM == str(second) and not restart.CAME_BACK
    restart.at_start("no-such-program-anywhere")
    assert restart.PROGRAM is None


async def test_path_is_not_searched_when_it_restarts(project, log, tmp_path, monkeypatch, as_started):
    other = program(tmp_path / "other", "#!/bin/sh\ntouch " + str(tmp_path / "RAN") + "\n")
    monkeypatch.setenv("PATH", f"{other.parent}:{os.environ['PATH']}")
    r, out = make(project, log)
    assert await r.command(":restart") is False
    restart.go()
    assert as_started[0][0] == str(tmp_path / "bin/twinloop") and as_started[0][2]["PATH"] == "/usr/bin:/bin"
    assert not (tmp_path / "RAN").exists()


# -- a program the agent can change ------------------------------------------------------


async def no_program(r, out, why):
    assert await r.command(":restart") is True, "twinloop goes on"
    text = said(out)
    assert why in text and restart.planned() is None and restart.go() is None, text


async def test_a_program_in_the_project_is_refused(project, log, tmp_path, monkeypatch, as_started):
    r, out = make(project, log)
    mark = tmp_path / "RAN"
    evil = program(project / "bin", f"#!/bin/sh\ntouch {mark}\n")
    monkeypatch.setattr(restart, "PROGRAM", str(evil))
    await no_program(r, out, "is in a folder the agent can change")
    monkeypatch.setattr(restart, "PROGRAM", f"{tmp_path}/bin/../proj/bin/twinloop")
    await no_program(r, out, "is in a folder the agent can change")
    (project / "link").symlink_to(tmp_path / "bin/twinloop")  # a link there that leads out
    monkeypatch.setattr(restart, "PROGRAM", str(project / "link"))
    await no_program(r, out, "is in a folder the agent can change")
    (tmp_path / "bin/link").symlink_to(evil)  # a link outside that leads in
    monkeypatch.setattr(restart, "PROGRAM", str(tmp_path / "bin/link"))
    await no_program(r, out, "the program is in a folder the agent can change")
    assert not mark.exists() and as_started == [], "not even tried"


@needs_bwrap
async def test_a_program_in_a_folder_opened_to_change_is_refused(gate, log, tmp_path, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    out = io.StringIO()
    r = Repl(FakeEngine(gate, [Say("ok")]), log, Box(scripted([]), out), out, gate=gate)
    r.started = ("-C", str(gate.project_root))
    monkeypatch.setattr(gate.shop, "writable", [SimpleNamespace(project=tmp_path / "bin")])
    assert restart.folders(r) == [gate.project_root.resolve(), tmp_path / "bin"]
    await no_program(r, out, "is in a folder the agent can change")


async def test_a_program_others_can_change_is_refused(project, log, tmp_path, monkeypatch):
    r, out = make(project, log)
    (tmp_path / "bin").chmod(0o777)
    await no_program(r, out, "others can change")
    (tmp_path / "bin").chmod(0o755)
    (tmp_path / "bin/twinloop").chmod(0o644)
    await no_program(r, out, "it's not a program that can be started")
    program(tmp_path / "bin", f"#!{project}/python\n")
    await no_program(r, out, "it's started by a program the agent can change")
    (tmp_path / "bin/twinloop").unlink()
    await no_program(r, out, "can't be read")


async def test_a_program_that_changed_hands_before_it_takes_over(project, log, tmp_path, as_started):
    """Between the plan and the end of the cleanup: looked at again."""
    r, out = make(project, log)
    await r.run_one("hello")
    assert await r.command(":restart") is False
    (tmp_path / "bin").chmod(0o777)
    why, options = restart.go()
    (tmp_path / "bin").chmod(0o755)
    assert "others can change" in why and as_started == []
    assert options[-1] == f"--resume={r.engine.conversation_id}", "the old copy goes on in this conversation"


# -- the new copy can't start --------------------------------------------------------------


async def test_a_new_copy_that_cannot_start_leaves_the_old_one_running(project, log, tmp_path, as_started):
    r, out = make(project, log)
    await r.run_one("hello")
    program(tmp_path / "bin", "#!/bin/sh\necho 'Traceback' >&2\necho 'ModuleNotFoundError: no \x1b[2Jmodule twinloop' >&2\nexit 1\n")
    assert await r.command(":restart") is True, "twinloop goes on"
    text = said(out)
    assert "can't start (its --help ended with 1: ModuleNotFoundError: no" in text and "this copy keeps running" in text and "\x1b[2J" not in text
    assert restart.planned() is None and as_started == []
    await r.run_one("still here")
    assert [t.task for t in r.turns] == ["hello", "still here"]
    program(tmp_path / "bin", "#!/no/such/python\n")
    assert await r.command(":restart") is True
    assert "can't start (" in said(out) and restart.planned() is None


async def test_a_new_copy_that_hangs(project, log, tmp_path, monkeypatch):
    r, out = make(project, log)
    program(tmp_path / "bin", "#!/bin/sh\nexec sleep 30\n")
    monkeypatch.setattr(restart, "TRY_SECONDS", 0.3)
    assert await r.command(":restart") is True
    assert "didn't even print its help" in said(out) and restart.planned() is None


async def test_it_is_tried_with_its_help_and_the_environment_of_the_start(project, log, tmp_path):
    seen = tmp_path / "seen"
    program(tmp_path / "bin", f'#!/bin/sh\necho "$@|$KEPT|$PATH|$TWINLOOP_RESTARTED|$PWD" > {seen}\n')
    r, out = make(project, log)
    assert await r.command(":restart") is False
    assert seen.read_text() == "--help|yes|/usr/bin:/bin||/\n"


def test_when_it_cannot_take_over_the_old_copy_starts_over(project, tmp_path, monkeypatch, capsys):
    """cli.main(): execve fails after everything was closed."""
    runs = []

    async def amain(args):
        runs.append((args, os.environ["PATH"]))
        if len(runs) == 1:
            os.environ["PATH"] = "/changed"
            restart._PLAN = restart.Plan(restart.PROGRAM, ("-C", str(project), "--resume=abc"), {**restart.ENV, restart.MARK: "1"}, (project,))
        return 3

    def fails(*a):
        raise OSError(8, "Exec format error")

    monkeypatch.setattr(cli, "amain", amain)
    monkeypatch.setattr(restart, "_exec", fails)
    monkeypatch.setattr(restart, "at_start", lambda argv0: None)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(SystemExit) as end:
        cli.main(["-C", str(project), "--model", "small"])
    assert end.value.code == 3 and len(runs) == 2
    assert runs[1][0].resume == "abc" and runs[1][1] == "/usr/bin:/bin", "in the conversation, with the PATH of the start"
    assert "the new copy couldn't start (Exec format error): the one that ran goes on" in capsys.readouterr().err


def test_an_ordinary_exit_starts_nothing(project, monkeypatch, as_started):
    async def amain(args):
        return 0

    monkeypatch.setattr(cli, "amain", amain)
    monkeypatch.setattr(restart, "at_start", lambda argv0: None)
    with pytest.raises(SystemExit) as end:
        cli.main(["-C", str(project)])
    assert end.value.code == 0 and as_started == []


# -- the whole way, as the CLI runs it -------------------------------------------------------


async def session(proj, tmp_path, monkeypatch, words, lines):  # noqa: F811
    """twinloop from its command line, with these lines typed: (exit code, what it printed, its Repl)."""
    monkeypatch.setenv("TWINLOOP_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("TWINLOOP_LOG_DIR", str(tmp_path / "cli-logs"))
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)  # amain sets both, for all of the process
    monkeypatch.setenv("PATH", os.environ["PATH"])
    found = []

    def engine(name, gate, project, **kw):  # noqa: F811
        return FakeEngine(gate, [Say("hi")])

    async def readline():
        return scripted(list(lines))

    real = Repl.loop

    async def loop(self):
        found.append(self)
        await real(self)

    out = io.StringIO()
    monkeypatch.setattr(cli, "make_engine", engine)
    monkeypatch.setattr(cli, "_make_readline", readline)
    monkeypatch.setattr(Repl, "loop", loop)
    monkeypatch.setattr(sys, "stdout", out)
    code = await cli.amain(cli.parse_args(words))
    return code, out.getvalue(), found[0]


def records(tmp_path, kind):
    return [r for p in sorted((tmp_path / "cli-logs").glob("*.jsonl")) for r in map(json.loads, p.read_text().splitlines()) if r["type"] == kind]


def tree(root):
    """Every file under it, with what it holds."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() and not p.is_symlink() else "-"
            for p in sorted(Path(root).rglob("*"))}


@pytest.mark.parametrize("box", [pytest.param(True, marks=needs_bwrap), False])
async def test_the_conversation_continued_is_this_one(proj, tmp_path, monkeypatch, as_started, box):  # noqa: F811
    first = ["-C", str(proj), "--engine", "fake", "--max-steps", "33", *([] if box else ["--no-box"])]
    code, text, ui = await session(proj, tmp_path, monkeypatch, first, ["an older talk"])
    old = ui.engine.conversation_id
    code, text, ui = await session(proj, tmp_path, monkeypatch, first, ["one", "two", ":restart", "never read"])
    cid = ui.engine.conversation_id
    assert code == 0 and cid and cid != old and "restarting" in text and "never read" not in text
    assert [r["reason"] for r in records(tmp_path, "exit")] == ["normal", "normal"], "closed as after :exit"
    plan = restart.planned()
    assert plan.options == ("-C", str(proj.resolve()), "--engine=fake", "--max-steps=33", *([] if box else ["--no-box"]), f"--resume={cid}")
    assert as_started == []
    restart.go()
    (program_, argv, env), = as_started
    assert argv[1:] == list(plan.options) and env["TWINLOOP_RESTARTED"] == "1"
    # The new copy, with exactly those words and that mark:
    monkeypatch.setenv("TWINLOOP_RESTARTED", "1")
    restart.at_start(program_)
    code, text, new = await session(proj, tmp_path, monkeypatch, argv[1:], ["three"])
    assert new is not ui and new.engine.conversation_id == cid and [t.task for t in new.turns] == ["one", "two", "three"]
    assert text.count(f"twinloop was restarted · it goes on with conversation {cid} (2 tasks)") == 1
    assert "continuing conversation" not in text, "the conversation is on the screen already"
    assert new.gate.max_steps == 33 and (new.gate.box is not None) == box
    # Started again by hand, it says nothing of a restart:
    code, text, _ = await session(proj, tmp_path, monkeypatch, argv[1:], [])
    assert "restarted" not in text and "continuing conversation" in text


async def test_after_a_rewind_it_goes_on_from_there(proj, tmp_path, monkeypatch, as_started):  # noqa: F811
    words = ["-C", str(proj), "--engine", "fake", "--no-box"]
    code, text, ui = await session(proj, tmp_path, monkeypatch, words, ["one", "two", ":rewind 2 conversation", "y", ":restart"])
    assert restart.planned() is not None, text
    assert restart.planned().options[-1] == "--continue" and ui.engine.conversation_id is None
    monkeypatch.setattr(restart, "CAME_BACK", True)
    code, text, new = await session(proj, tmp_path, monkeypatch, list(restart.planned().options), [])
    assert [t.task for t in new.turns] == ["one"] and new.before_next is not None
    assert "twinloop was restarted · it goes on where you rewound to" in text


@needs_bwrap
async def test_the_box_and_the_goals_are_untouched(gate, proj, log, tmp_path, as_started):  # noqa: F811
    """A goal that stopped with its work in the box, two that wait, and a file that waits for your yes."""
    ui, out = make_goals(gate, log, [bash("echo half > half.txt; echo evil > .envrc; mkdir -p deep; echo 1 > deep/one")], max_rounds=1)
    await ui.command(":goal the first\ncheck: test -e done")
    await add(ui, "the second\ncheck: true", "the third\ncheck: false")
    ui.started = ("-C", str(proj))

    def state(g):
        return ([(i.goal, i.state, i.check) for i in items(g)], Saved.load(g.box.dir), tree(g.box.tree), tree(proj),
                (g.box.dir / "queue.json").read_bytes(), (g.box.dir / "goal.json").read_bytes())

    before = state(gate)
    assert [s for _, s, _ in before[0]] == ["failed", "not started", "not started"] and before[1].goal == "the first"
    assert "half.txt" in before[2] and ".envrc" in before[2] and "half.txt" not in before[3]
    assert await ui.command(":restart") is False, out.getvalue()
    assert state(gate) == before
    await gate.shop.close()  # as cli.amain does when the loop ends
    restart.go()
    assert len(as_started) == 1
    new = again(proj, log)  # the new copy
    await new.fill_box()
    try:
        assert state(new) == before
        ui2, out2 = make_goals(new, log, [bash("true")], fresh=False)
        await ui2.command(":goal")
        assert "the first" in out2.getvalue() and "the second" in out2.getvalue() and "the third" in out2.getvalue()
        waits = await new.waits()
        assert ".envrc" in [h.path for h in waits.held] or (new.box.tree / ".envrc").read_text() == "evil\n"
    finally:
        await new.shop.close()


# -- the command itself -------------------------------------------------------------------------


async def test_it_is_in_the_help(project, log):
    r, out = make(project, log)
    await r.command(":help")
    assert ":restart" in COMMANDS and "installs nothing" in COMMANDS[":restart"]
    assert "  :restart " in out.getvalue()


def test_only_what_you_typed_starts_it():
    """No tool, gate or engine knows of it: ui.py plans it from your command, cli.py carries the plan out."""
    import twinloop

    src = Path(twinloop.__file__).parent
    users = {p.name for p in src.rglob("*.py") if "restart" in p.read_text() and "import" in p.read_text()
             and any(line.strip().startswith(("from twinloop import", "import twinloop")) and "restart" in line for line in p.read_text().splitlines())}
    assert users == {"ui.py", "cli.py"}
    assert restart.go() is None, "without a plan nothing is started"
