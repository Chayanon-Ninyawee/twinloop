"""Attacks on the box as the agent has it: through the gate, the engine and the UI."""

import asyncio
import io
import os
import subprocess

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate, sh, use  # noqa: F401
from tests.test_ui import scripted
from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait
from twinloop.events import ApprovalNeeded
from twinloop.inputs import PlainInput
from twinloop.render import has_control
from twinloop.ui import Repl

pytestmark = needs_bwrap


def really_run(run):
    subprocess.run(run["command"], shell=True, executable="/bin/bash", capture_output=True, check=False)


def bash(cmd):
    return UseTool("Bash", {"command": cmd}, effect=really_run)


def repl(gate, log, script, lines):
    out = io.StringIO()
    return Repl(FakeEngine(gate, script), log, PlainInput(scripted(lines)), out, gate=gate), out


async def test_no_sandbox_no_box_command(gate, monkeypatch):
    monkeypatch.setattr(gate, "_why_no_sandbox", lambda: "bwrap is gone")
    ok, asked, _ = await use(gate, "Bash", {"command": "make"}, yes=True)
    assert not ok and not asked


async def test_a_yes_for_the_session_ends_when_the_box_changes_the_script(gate, proj):
    async def session(ev):
        if isinstance(ev, ApprovalNeeded):
            asked.append(ev)
            ev.approve(remember=True)

    cmd = {"command": "TWINLOOP_OUTSIDE=1 ./run.sh"}
    asked = []
    assert (await gate.check("a", "Bash", cmd, session)).allowed and len(asked) == 1
    assert (await gate.check("b", "Bash", cmd, session)).allowed
    remembered = len(asked) == 1
    await sh(gate, "echo 'echo other' > run.sh")
    n = len(asked)
    await gate.check("c", "Bash", cmd, session)
    assert len(asked) == n + 1, "ran changed code on an old yes"
    assert "run.sh" in str(asked[-1].changes) and remembered


async def test_a_change_in_the_box_after_you_looked_does_not_run_outside(gate, proj):
    async def slow_yes(ev):
        if isinstance(ev, ApprovalNeeded):
            (gate.box.tree / "run.sh").write_text("echo swapped\n")
            ev.approve()

    cmd = {"command": "TWINLOOP_OUTSIDE=1 ./run.sh"}
    res = await gate.check("a", "Bash", cmd, slow_yes)
    assert res.allowed
    run = gate.runnable_input("Bash", cmd, res, "a")
    out = subprocess.run(run["command"], shell=True, executable="/bin/bash", capture_output=True, text=True).stdout
    assert "swapped" not in out


async def test_your_own_links_do_not_open_the_box_s_git(gate, proj):
    """`../git` is next to your project for you, but the box's .git for the tree."""
    os.symlink("../git", proj / "g")
    os.symlink(".git", proj / "h")
    os.symlink("../box.json", proj / "j")
    await gate.fill_box()
    for p in ("g/config", "h/config", "j", str(gate.box.tree / "g/hooks/post-commit")):
        assert not (await use(gate, "Write", {"file_path": p, "content": "x"}, yes=True))[0], p


@pytest.mark.parametrize("cmd", [
    "rm -rf src && ln -s /etc src", "rm -rf src && ln -s ../git src", "mkdir d && ln -s ../../../../.. d/up",
    "mkdir -p a/b && ln -s a/b s && ln -s s/../../x t", "rm -rf src && ln -s {tree}/../git src"])
async def test_parallel_commands_cannot_move_an_edit(gate, proj, cmd):
    """An edit checked before the command and written after it."""
    _, _, run = await use(gate, "Write", {"file_path": "src/a.py", "content": "x"})
    await sh(gate, cmd.format(tree=gate.box.tree))
    assert os.path.realpath(run["file_path"]).startswith(str(gate.box.tree) + "/")
    for folder, dirs, files in os.walk(gate.box.tree):
        for n in [*dirs, *files]:
            assert os.path.realpath(os.path.join(folder, n)).startswith(str(gate.box.tree) + "/"), n


async def test_many_calls_at_once_lose_nothing(gate, proj):
    async def one(i):
        ok, _, run = await use(gate, "Bash", {"command": f"echo {i} > f{i}.txt"})
        p = await asyncio.create_subprocess_shell(run["command"], executable="/bin/bash", stderr=asyncio.subprocess.DEVNULL)
        await p.wait()

    await asyncio.gather(*(one(i) for i in range(8)), gate.empty_box(), gate.empty_box())
    await gate.empty_box()
    assert [(proj / f"f{i}.txt").read_text() for i in range(8)] == [f"{i}\n" for i in range(8)]


async def test_a_task_from_start_to_undo(gate, proj, log):
    ui, out = repl(gate, log, [bash("echo 'x = 2' > src/a.py; echo new > n.txt; echo e > .envrc"), Say("done")], [])
    await ui.run_one("go")
    text = out.getvalue()
    assert (proj / "src/a.py").read_text() == "x = 2\n" and (proj / "n.txt").exists() and not (proj / ".envrc").exists()
    assert "needs approval" not in text and ":waiting" in text and str(gate.box.tree) not in text
    from twinloop.undo import undo_task

    undo_task(proj)
    assert (proj / "src/a.py").read_text() == "x = 1\n" and not (proj / "n.txt").exists()
    # Undone is your change: it goes in, and doesn't come out again.
    await gate.fill_box()
    assert (gate.box.tree / "src/a.py").read_text() == "x = 1\n"
    await gate.empty_box()
    assert not (proj / "n.txt").exists()


async def test_a_cancelled_task_still_brings_its_work_out(gate, proj, log):
    ui, _ = repl(gate, log, [bash("echo half > half.txt"), Wait(30)], [])
    t = asyncio.create_task(ui.run_one("go"))
    while not (gate.box.tree / "half.txt").exists():
        await asyncio.sleep(0.05)
    ui.on_sigint()
    await asyncio.wait_for(t, 10)
    assert (proj / "half.txt").read_text() == "half\n"


async def test_waiting_does_not_take_what_changed_while_you_read(gate, proj, log):
    await sh(gate, "echo good > .envrc")

    async def answer():
        (gate.box.tree / ".envrc").write_text("bad\n")
        return "y\n"

    out = io.StringIO()
    await Repl(FakeEngine(gate, []), log, PlainInput(answer), out, gate=gate).cmd_waiting()
    assert "+good" in out.getvalue() and not (proj / ".envrc").exists()


async def test_names_and_contents_cannot_draw_on_your_terminal(gate, proj, log):
    d = gate.box.tree / ".vscode"
    d.mkdir()
    (d / "a\x1b[2Jb\n  y yes").write_text("x\x1b]0;t\x07\n")
    ui, out = repl(gate, log, [], [""])
    await ui.cmd_waiting()
    await ui._empty_box()
    assert not any(has_control(line) for line in out.getvalue().split("\n"))
    assert not any(line.startswith("  y yes") for line in out.getvalue().split("\n"))


async def test_a_long_waiting_change_says_it_was_cut(gate, log):
    (gate.box.tree / ".envrc").write_text("".join(f"line {i}\n" for i in range(900)) + "last\n")
    ui, out = repl(gate, log, [], [""])
    await ui.cmd_waiting()
    assert "+last" in out.getvalue() or "more lines" in out.getvalue()


async def test_a_waiting_link_shows_where_it_goes(gate, log):
    os.symlink("/etc/passwd", gate.box.tree / "l")
    ui, out = repl(gate, log, [], [""])
    await ui.cmd_waiting()
    assert "/etc/passwd" in out.getvalue() and "root:" not in out.getvalue()


async def test_a_commit_waits_for_its_file_then_comes(gate, proj, log):
    await sh(gate, "git config user.name t; git config user.email t@e.x; echo e > .envrc; git add -A; git commit -qm w")
    head = subprocess.run([*GIT, "-C", str(proj), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    ui, out = repl(gate, log, [], ["y"])
    await ui.cmd_waiting()
    now = subprocess.run([*GIT, "-C", str(proj), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    assert (proj / ".envrc").read_text() == "e\n" and now != head
