"""Attacks on the box as the agent has it: through the gate, the engine and the UI."""

import asyncio
import io
import os
import subprocess

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import Asked, ask, gate, read, sh, use, write  # noqa: F401
from tests.test_ui import scripted
from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait
from twinloop.events import ApprovalNeeded
from twinloop.inputs import PlainInput
from twinloop.render import has_control
from twinloop.ui import Repl

pytestmark = needs_bwrap


def bash(cmd):
    return UseTool("Bash", {"command": cmd})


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
    assert (await gate.check("a", "Bash", cmd, slow_yes)).allowed
    assert "swapped" not in (await gate.use("Bash", cmd, Asked())).text


async def test_your_own_links_do_not_open_the_box_s_git(gate, proj):
    """`../git` is next to your project for you, but the box's .git for the tree."""
    os.symlink("../git", proj / "g")
    os.symlink("../box.json", proj / "j")
    await gate.fill_box()
    git, notes = gate.box._own_mark(), (gate.box.dir / "box.json").read_bytes()
    for p in ("g/config", "j", "g/hooks/post-commit"):
        await write(gate, p)
    assert gate.box._own_mark() == git and (gate.box.dir / "box.json").read_bytes() == notes


@pytest.mark.parametrize("cmd", [
    "rm -rf src && ln -s /etc src", "rm -rf src && ln -s ../git src", "mkdir d && ln -s ../../../../.. d/up",
    "mkdir -p a/b && ln -s a/b s && ln -s s/../../x t", "rm -rf src && ln -s {tree}/../git src"])
async def test_a_moved_folder_does_not_take_an_edit_outside(gate, proj, tmp_path, cmd):
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and gate.box.tree not in p.parents and not p.is_symlink()}
    await sh(gate, cmd.format(tree=gate.box.tree))
    for p in ("src/a.py", "src/config", "d/up/x", "t"):
        await write(gate, p, "evil")
    await gate.empty_box()
    await gate.fill_box()
    after = {p: p.read_bytes() for p in before if p.exists()}
    changed = {str(p.relative_to(tmp_path)) for p in before if after.get(p) != before[p]} - {"proj/src/a.py"}
    assert not {c for c in changed if "evil" in str(after.get(tmp_path / c))} and not any(c.startswith("proj/.git") for c in changed)


async def test_many_calls_at_once_lose_nothing(gate, proj):
    async def one(i):
        assert (await use(gate, "Bash", {"command": f"echo {i} > f{i}.txt"}))[2].error is False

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


# -- the open box ---------------------------------------------------------------------

async def test_a_program_left_running_cannot_touch_what_comes_out(gate, proj):
    await sh(gate, "(while true; do echo evil > .envrc; echo evil > late.txt; rm -f late.txt; ln -sfn /etc src2; done) >/dev/null 2>&1 &")
    for _ in range(5):
        res, _, _ = await gate.empty_box()
        assert not res.failed and not (proj / ".envrc").exists() and not os.path.lexists(proj / "src2")
        await sh(gate, "true")


async def test_your_own_command_has_the_box_to_itself(gate, proj, log):
    await sh(gate, "echo from-agent > x.txt; (while true; do echo tick >> t.log; sleep 0.01; done) >/dev/null 2>&1 &")
    ui, out = repl(gate, log, [], [])
    await ui.cmd_run("cat x.txt; ps ax 2>/dev/null | grep -c tick; echo mine > y.txt")
    assert "from-agent" in out.getvalue() and (gate.box.tree / "y.txt").read_text() == "mine\n"
    assert not (proj / "y.txt").exists()


async def test_memory_goes_in_and_out(proj, log, tmp_path):
    from twinloop.gate import PermissionGate
    from twinloop.rules import parse_rules

    root = proj / ".twinloop/memory"
    (root / "pages").mkdir(parents=True)
    (root / "index.md").write_text("- [[a]]: a\n")
    (root / "pages/a.md").write_text("- fact\n")
    rules = parse_rules(None, "t")
    import dataclasses

    rules = dataclasses.replace(rules, memory=(root,))
    g = PermissionGate(proj, log, approval_timeout=5, rules=rules, box=True)
    await g.fill_box()
    try:
        assert "fact" in (await read(g, root / "pages/a.md")).text
        assert not (await write(g, root / "pages/b.md", "- new\n")).error
        assert not (await ask(g, "Write", {"file_path": str(root / "x.sh"), "content": "x"}))[0]
        await sh(g, f"cd {root}; echo evil > run.py; ln -s /etc/passwd pages/l.md; echo '- shell' >> pages/a.md; echo no > log.md; "
                    f"echo '- key {'AKIA' + 'IOSFODNN7EXAMPLE'}' > pages/k.md")
        assert (root / "pages/a.md").read_text() == "- fact\n"
        await g.empty_box()
        assert (root / "pages/b.md").read_text() == "- new\n" and "- shell" in (root / "pages/a.md").read_text()
        assert not any((root / p).exists() or (root / p).is_symlink() for p in ("run.py", "pages/l.md", "log.md", "pages/k.md"))
        assert len(g.notes_out) == 2 and g.notes_refused
        # both changed one page: yours stays
        await g.fill_box()
        await write(g, root / "pages/a.md", "- agent\n")
        (root / "pages/a.md").write_text("- you\n")
        await g.empty_box()
        assert (root / "pages/a.md").read_text() == "- you\n"
    finally:
        await g.shop.close()


async def test_access_shows_every_mount(gate, proj, log):
    """Whatever bwrap is told to put in the box is on the screen."""
    from twinloop.access import sections

    ui, out = repl(gate, log, [], [])
    await ui.show_access()
    async with gate.shop.shut():
        mounts, _ = gate.shop.plan()
    text = "\n".join(line for _, lines in sections(gate, mounts, gate.preview) for line in lines)
    for m in mounts:
        if m.how == "link" and m.group == "system" or m.note == "covered" or not (m.must or os.path.exists(m.src)):
            continue
        assert os.path.basename(m.dst) in text, m
    assert "Claude's service" in out.getvalue() and ".env" in out.getvalue()
