"""The goal queue, with the real gate and a real box. The numbers are the
requirements it was built to; many of these tests try to get around them."""

import functools
import asyncio
import io
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_folder_write import opened
from tests.test_folderdoor import home, lib  # noqa: F401
from tests.test_goal import bash, make, records
from twinloop import aside, folderdoor, goalqueue, installs, sandbox
from twinloop.engines.fake import Crash, Say, UseTool, Wait
from twinloop.gate import PermissionGate
from twinloop.goal import GoalConfig, Saved
from twinloop.inputs import COMMANDS
from twinloop.rules import parse_rules
from twinloop.undo import undo_task

pytestmark = needs_bwrap
make = functools.partial(make, fresh=False)  # these tests go on with what stopped or waits


def items(gate):  # noqa: F811
    return goalqueue.load(gate.box.dir)


def states(gate):  # noqa: F811
    return [i.state for i in items(gate)]


async def add(ui, *goals):
    """Goals that wait, as when you type them while something runs."""
    for text in goals:
        try:
            goalqueue.put(ui, *await goalqueue.its_own(ui, text))
        except ValueError as exc:
            ui.r.warn(f"not started: {exc}")


def summary(out):
    text = out.getvalue()
    return text[max(text.rfind("goals finished:"), text.rfind("goals stopped:")):]


def again(proj, log):  # noqa: F811
    """twinloop, started again."""
    return PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True)


def own_packages(gate):  # noqa: F811
    """As if the agent had installed something in the box."""
    tools = installs.tools_dir(gate.box.state, gate.project_root)
    for name in (".venv", "node_modules"):
        (tools / name).mkdir(parents=True, exist_ok=True)
        (tools / f"{name}.from").write_text(installs._signature(gate.project_root / name))
    return tools


def subjects(path):
    return subprocess.run([*GIT, "-C", str(path), "log", "--all", "--format=%s"], capture_output=True, text=True).stdout.split()


# -- 1, 2, 3: the list -------------------------------------------------------------------


@pytest.mark.parametrize("text,want", [
    ("a goal", ("a goal", None, None)),
    ("a goal\nmore\n\ncheck: make test\nfreeze: a b\n", ("a goal\nmore", "make test", ["a", "b"])),
    ("a goal\nFreeze: none\nCheck: x: y", ("a goal", "x: y", [])),
    ("check: this first\nthen write docs", ("check: this first\nthen write docs", None, None)),
    ("check: x", ("", "x", None)),
])
def test_what_you_type(text, want):
    assert goalqueue.split(text) == want


@pytest.mark.parametrize("bad", ["g\ncheck:", "g\nfreeze:", "g\ncheck: a\ncheck: b"])
def test_unclear_lines_are_refused(bad):
    with pytest.raises(ValueError):
        goalqueue.split(bad)


async def test_each_goal_has_its_own_check_and_frozen_files(gate, proj, log):  # noqa: F811
    """The agent changes both files in both goals: each goal puts back only its own."""
    ui, out = make(gate, log, [bash("echo bad > src/a.py; echo bad > run.sh; echo 1 >> n")])
    ran = []
    real = gate.run_check

    async def watch(check, *a, **kw):
        ran.append(check)
        return await real(check, *a, **kw)

    gate.run_check = watch
    await add(ui, "one\ncheck: grep -q x src/a.py && grep -q bad run.sh\nfreeze: src/a.py",
              "two\ncheck: grep -q bad src/a.py && grep -q bad run.sh\nfreeze: none")
    await ui.command(":goal continue")
    assert states(gate) == ["passed", "passed"], out.getvalue()
    assert [c.split()[2] for c in dict.fromkeys(ran)] == ["x", "bad"]
    assert "one" in out.getvalue() and (proj / "src/a.py").read_text() == "bad\n"
    assert Saved.load(gate.box.dir) == Saved(), "nothing of a goal that is over stays"


async def test_nothing_is_queued_without_a_check_of_its_own(gate, proj, log):  # noqa: F811
    """Also when the project had a `:check` and a `:freeze` before every goal had its own."""
    ui, out = make(gate, log, [bash("echo bad > src/a.py; echo 1 > a")])
    (gate.box.dir / "goal.json").write_text(json.dumps({"check": "test -e a", "freeze": ["src/a.py"]}))
    await add(ui, "nothing to check it with")
    assert "not started" in out.getvalue() and "it has no check" in out.getvalue() and "send it alone without a check: line" in out.getvalue() and not items(gate)
    await add(ui, "one\ncheck: test -e a\nfreeze: src/a.py")
    text = out.getvalue()
    assert "check: test -e a\n" in text and "frozen: src/a.py\n" in text and "a copy of" not in text
    [item] = items(gate)
    assert (item.check, item.freeze) == ("test -e a", ["src/a.py"])
    await ui.command(":goal continue")
    assert states(gate) == ["passed"] and (proj / "a").exists() and (proj / "src/a.py").read_text() == "x = 1\n"


@pytest.mark.parametrize("text,why", [
    ("", "no goal"), ("check: true", "no goal"), ("g\ncheck: TWINLOOP_OUTSIDE=1 true", "only runs in the box"),
    ("g\ncheck: true\nfreeze: nope.py", "nope.py"), ("g\ncheck: true\nfreeze: ../x", "../x"), ("g\ncheck: true\nfreeze: .env", ".env"),
])
async def test_what_isn_t_queued(gate, log, text, why):  # noqa: F811
    ui, out = make(gate, log, [Say("a")])
    await add(ui, text)
    assert "not started" in out.getvalue() and why in out.getvalue() and not items(gate)


async def test_see_reorder_and_remove(gate, log):  # noqa: F811
    ui, out = make(gate, log, [Say("a")])
    await ui.command(":goal")
    assert "no goals are listed" not in out.getvalue() and ":goal <what you want>" in out.getvalue()
    await add(ui, *(f"goal-{x}\ncheck: check-{x}\nfreeze: src/a.py" for x in "abc"))
    await ui.command(":goal move 3 1")
    out.truncate(0)
    await ui.command(":goal")
    text = out.getvalue()
    assert re.findall(r"goal-(\w)", text) == re.findall(r"check-(\w)", text) == ["c", "a", "b"]
    assert text.count("not started") == 3 and text.count("frozen: src/a.py") == 3
    await ui.command(":goal remove 2")
    assert [i.goal for i in items(gate)] == ["goal-c", "goal-b"]
    for bad in ("move 1", "move 1 9", "move 0 1", "remove", "remove 7", "remove x", "remove ²", "nope", "start now", "drop 1", "continue 1", "out 1"):
        await ui.command(f":goal {bad}")
    assert [i.goal for i in items(gate)] == ["goal-c", "goal-b"] and not ui.engine.history


async def test_the_old_command_says_where_it_went(gate, log):  # noqa: F811
    """One way to do it: `:queue` is gone, and so is `:goal always`."""
    ui, out = make(gate, log, [Say("a")])
    for old in (":queue", ":queue add x\ncheck: true", ":queue start", ":goal always on"):
        await ui.command(old)
    text = out.getvalue()
    assert text.count(":queue is gone") == 3 and ":goal continue" in text and "always_continue" in text
    assert not items(gate) and not ui.engine.history and not ui.goal_config.always_continue
    assert ":queue" not in COMMANDS and "always" not in COMMANDS[":goal"]


async def test_the_list_while_it_runs(gate, log):  # noqa: F811
    """You can add and look meanwhile. What runs can't be removed, and a second start isn't possible."""
    ui, out = make(gate, log, [bash("echo 1 >> n")])
    real = gate.run_check
    did = []

    async def typed(*a, **kw):
        if not did:
            did.append(1)
            for line in (":goal remove 1", ":goal continue", ":goal drop 1", ":goal", ":goal late\ncheck: test -e n"):
                await ui._busy_command(line)
        return await real(*a, **kw)

    gate.run_check = typed
    await add(ui, "one\ncheck: test -e n")
    await ui.command(":goal continue")
    text = out.getvalue()
    assert "it's being worked on" in text and text.count("not while a task is running") == 2 and "1 ▶ running" in text
    assert states(gate) == ["passed", "passed"] and [i.goal for i in items(gate)] == ["one", "late"]


# -- 4, 5: running it ----------------------------------------------------------------------


async def test_one_after_another_each_with_its_own_undo(gate, proj, log):  # noqa: F811
    git = "git -c user.name=a -c user.email=a@b"
    ui, out = make(gate, log, [bash(f"echo 1 > a; git add a; {git} commit -qm first-goal")], [bash("ls > saw; echo 2 > b; echo 2 > src/a.py")],
                   [bash("echo 3 > c; echo 3 > src/a.py")])
    there = []
    real = gate.fill_box

    async def watch(*a):
        there.append([f for f in "abc" if (proj / f).exists()])
        return await real(*a)

    gate.fill_box = watch
    await add(ui, *(f"make {f}\ncheck: test -e {f}" for f in "abc"))
    asked = []
    ui.read_line = lambda *a, **kw: asked.append(a)
    await ui.command(":goal continue")
    assert states(gate) == ["passed"] * 3, out.getvalue()
    assert not asked and "a" in (proj / "saw").read_text().split()
    assert [] in there and ["a"] in there and ["a", "b"] in there, "a goal started before the one before it came out"
    assert out.getvalue().count("goal reached") == 3 and "goals finished: 3 of 3" in summary(out)
    undo_task(proj)
    assert [(proj / f).exists() for f in "abc"] == [True, True, False] and (proj / "src/a.py").read_text() == "2\n"
    assert "first-goal" in subjects(proj)
    undo_task(proj)
    assert [(proj / f).exists() for f in "abc"] == [True, False, False] and (proj / "src/a.py").read_text() == "x = 1\n"


async def test_each_goal_has_its_own_conversation(gate, log):  # noqa: F811
    ui, _ = make(gate, log, [bash("echo 1 >> n")])
    seen = []
    real = gate.run_check

    async def watch(*a, **kw):
        seen.append(list(ui.engine.history))
        return await real(*a, **kw)

    gate.run_check = watch
    await add(ui, "FIRST\ncheck: test -e n", "SECOND\ncheck: test -e n")
    await ui.command(":goal continue")
    assert len(seen) == 2 and "FIRST" in seen[0][0] and len(seen[1]) == 1 and "FIRST" not in seen[1][0]


async def test_your_own_work_in_the_box_first(gate, proj, log):  # noqa: F811
    """What was in the box before is no part of the first goal."""
    ui, out = make(gate, log, [bash("ls -a > saw; echo 1 > a")])
    (gate.box.tree / "early").write_text("1")
    (gate.box.tree / ".envrc").write_text("evil")
    await add(ui, "one\ncheck: test -e a")
    await ui.command(":goal continue")
    saw = (proj / "saw").read_text().split()
    assert "early" in saw and ".envrc" not in saw and not (proj / ".envrc").exists()
    undo_task(proj)
    assert (proj / "early").exists() and not (proj / "a").exists()
    assert "left from before" not in summary(out) and states(gate) == ["passed", "earlier"]


async def test_not_while_another_goal_is_stopped(gate, log):  # noqa: F811
    ui, out = make(gate, log, [Say("x")], rounds=1)
    await ui.command(":goal other\ncheck: false")
    n = len(ui.engine.history)
    await add(ui, "one\ncheck: true")
    await ui.command(":goal continue")
    assert len(ui.engine.history) > n, "the goal that stopped goes on first"
    assert states(gate) == ["failed", "not started"] and Saved.load(gate.box.dir).goal == "other"


# -- 6: held files ---------------------------------------------------------------------------


async def test_held_files_stay_out_and_the_queue_goes_on(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo evil > .envrc; cp .envrc /tmp/copy; echo 1 > a; (while true; do echo evil > .envrc; sleep 0.02; done) >/dev/null 2>&1 &")],
                   [bash("cat .envrc /tmp/copy > saw 2>&1; sleep 0.2; ls -a >> saw; echo 2 > b")], lines=["", "y"])
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e b")
    await ui.command(":goal continue")
    saw = (proj / "saw").read_text()
    assert states(gate) == ["passed", "passed"] and "evil" not in saw and ".envrc" not in saw.split()
    assert (proj / "a").exists() and (proj / "b").exists() and not (proj / ".envrc").exists()
    assert not (gate.box.tree / ".envrc").exists()
    assert ".envrc" in summary(out) and items(gate)[0].held == [".envrc"] and not items(gate)[1].held
    await ui.command(":waiting")  # Enter: later
    assert not (proj / ".envrc").exists() and aside.kept(gate.box.dir, items(gate)[0].id)
    await ui.command(":waiting")  # y
    assert (proj / ".envrc").read_text() == "evil\n" and not aside.every(gate.box.dir) and not items(gate)[0].held
    undo_task(proj)
    assert not (proj / ".envrc").exists() and (proj / "a").exists() and (proj / "b").exists()


async def test_held_files_can_be_dropped_after_a_restart(gate, proj, log):  # noqa: F811
    ui, _ = make(gate, log, [bash("echo evil > .envrc; echo 1 > a")])
    await add(ui, "one\ncheck: test -e a")
    await ui.command(":goal continue")
    await gate.shop.close()
    g = again(proj, log)
    try:
        ui, out = make(g, log, [Say("x")], lines=["n"])
        await ui.command(":waiting")
        assert ".envrc" in out.getvalue() and not (proj / ".envrc").exists() and not aside.every(g.box.dir)
        await ui.command(":waiting")
        assert "nothing waits" in out.getvalue()
    finally:
        await g.shop.close()


async def test_a_conflict_with_you_stays_out_of_the_next_goal(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo agent > src/a.py; echo 1 > a")], [bash("cat src/a.py > saw; echo 2 > b")])
    real = gate.run_check

    async def typed(*a, **kw):
        (proj / "src/a.py").write_text("you\n")
        return await real(*a, **kw)

    gate.run_check = typed
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e b")
    await ui.command(":goal continue")
    assert (proj / "src/a.py").read_text() == "you\n" == (proj / "saw").read_text(), out.getvalue()
    assert "src/a.py" in summary(out)


async def test_work_that_cannot_come_out_did_not_pass(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo 1 > a")])
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e a")

    async def full(*a, **kw):
        raise OSError("disk full")

    real, gate.empty_box = gate.empty_box, full
    await ui.command(":goal continue")
    gate.empty_box = real
    assert states(gate) == ["failed", "not started"] and "couldn't be brought out" in summary(out)
    await ui.command(":goal out 1")
    assert (proj / "a").exists() and states(gate) == ["out", "not started"]


# -- 7: it stops -----------------------------------------------------------------------------


async def test_it_stops_when_a_goal_fails(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo 1 > a")], [bash("echo half > half")], rounds=1)
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e fixed", "three\ncheck: true")
    await ui.command(":goal continue")
    assert states(gate) == ["passed", "failed", "not started"]
    text = summary(out)
    assert "goals stopped: 1 of 3" in text and "✓ passed" in text and "✗ failed" in text and "not started" in text and ":goal continue" in text
    assert not (proj / "half").exists() and (gate.box.tree / "half").exists()
    assert "one" in text and "two" in text and "three" in text
    # You fix it, and the same goal goes on with its own check, then the rest.
    (proj / "fixed").write_text("")
    await ui.command(":goal continue")
    assert states(gate) == ["passed"] * 3 and (proj / "half").exists() and Saved.load(gate.box.dir) == Saved()


async def test_it_stops_when_a_goal_needs_you(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [Say("STOP: needs you, which colour?")], [bash("echo 1 > a")], rounds=1)
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e a")
    await ui.command(":goal continue")
    assert states(gate) == ["needs you", "not started"] and "which colour?" in summary(out)
    await ui.command(":goal continue blue")
    assert "blue" in json.dumps(records(log, "goal")[-2]["also"]), "your answer went along"
    assert states(gate) == ["passed", "passed"], "and then the goals that waited"


@pytest.mark.parametrize("skip", ["stop", "skip"])
async def test_ctrl_c_always_stops_the_queue(gate, proj, log, skip):  # noqa: F811
    ui, out = make(gate, log, [bash("echo 1 > h"), Wait(30)], queue=skip)
    await add(ui, "one\ncheck: false", "two\ncheck: true")
    t = asyncio.create_task(ui.command(":goal continue"))
    async with asyncio.timeout(20):
        while not (gate.box.tree / "h").exists():
            await asyncio.sleep(0.05)
        ui.on_sigint()
        await t
    assert states(gate) == ["stopped", "not started"] and not ui.exit_requested and ui.queue_run is None
    assert (gate.box.tree / "h").exists() and not (proj / "h").exists() and "you stopped it" in summary(out)


async def test_ctrl_c_between_two_goals(gate, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo 1 > a")])
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e a")
    real = ui.empty_box

    async def between(*a, **kw):
        if ui.goal is None and ui.queue_run.at.startswith("1"):
            ui.on_sigint()
        return await real(*a, **kw)

    ui.empty_box = between
    await ui.command(":goal continue")
    assert states(gate) == ["passed", "not started"] and not ui.exit_requested and not ui._interrupt.is_set()


async def test_an_unread_message_is_not_for_the_next_goal(gate, log):  # noqa: F811
    ui, _ = make(gate, log, [bash("echo 1 > a")])
    real = gate.run_check

    async def typed(*a, **kw):
        if len(items(gate)) and states(gate)[0] == "running":
            ui.send_while_running("ONLY FOR ONE")
        return await real(*a, **kw)

    gate.run_check = typed
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e a")
    await ui.command(":goal continue")
    assert states(gate) == ["passed", "passed"] and not any("ONLY FOR ONE" in t for t in ui.engine.history)


# -- 8: skipping ------------------------------------------------------------------------------


def test_the_setting():
    assert GoalConfig.parse(None, "t").queue == "stop" and GoalConfig.parse({"queue": "skip"}, "t").queue == "skip"
    for bad in ("Skip", True, ["skip"], ""):
        with pytest.raises(ValueError):
            GoalConfig.parse({"queue": bad}, "t")


async def test_the_project_cannot_make_it_skip(tmp_path):
    from twinloop import projectfile

    text = Path(projectfile.__file__).read_text()
    assert "goal" not in re.findall(r'^\s*"(\w+)":', text, re.M), "a project's file must not set [goal]"


async def test_nothing_of_a_failed_goal_reaches_the_next(gate, proj, log):  # noqa: F811
    """Files, commits, branches, stashes, git config, ignored files, /tmp,
    packages, a program still running, and folders that can't be read."""
    git = "git -c user.name=a -c user.email=a@b"
    leave = (f"echo LEAK > leak; mkdir -p .venv/bin node_modules/x; echo LEAK > .venv/bin/leak; echo LEAK > node_modules/x/leak; "
             f"echo leak-ignored >> .gitignore; echo LEAK > leak-ignored; "
             f"echo 1 > c; git add c; {git} commit -qm LEAK; git branch leak-branch; echo 2 > c; {git} stash -q; git config leak.leak LEAK; "
             f"echo LEAK > /tmp/leak; mkdir locked; echo LEAK > locked/leak; chmod 0 locked; "
             "(while true; do echo LEAK > leak; echo LEAK > /tmp/leak; sleep 0.02; done) >/dev/null 2>&1 & sleep 0.1")
    look = ("sleep 0.3; { ls -aR . /tmp; git log --all --format=%s; git stash list; git branch -a; git config -l; "
            "ps ax 2>/dev/null; ls .venv/bin node_modules; } > saw 2>&1; echo 1 > ok")
    tools = own_packages(gate)
    before = subjects(proj)
    ui, out = make(gate, log, [bash(leave)], [bash(look)], max_rounds=1, queue="skip")
    await add(ui, "one\ncheck: false", "two\ncheck: test -e ok")
    await ui.command(":goal continue")
    assert states(gate) == ["failed", "passed"], out.getvalue()
    saw = (proj / "saw").read_text()
    assert "leak" not in saw.lower(), saw
    kept = aside.place(gate.box.dir, items(gate)[0].id)
    assert (kept / "packages/.venv/bin/leak").exists() and (kept / "tmp/leak").exists() and (kept / "tree/locked").exists()
    assert subjects(proj) == before and "LEAK" not in subprocess.run(["grep", "-rl", "LEAK", str(proj)], capture_output=True, text=True).stdout
    for there in (gate.box.tree, gate.box.dir / "git", tools, sandbox.session_tmp(gate.box.state, gate.started_ns)):
        assert not subprocess.run(["grep", "-rl", "LEAK", str(there)], capture_output=True, text=True).stdout, there
    text = summary(out)
    assert "goals finished: 1 of 2" in text and "set aside" in text and ":goal continue 1" in text


async def test_folders_you_opened_too(gate, proj, lib, log):  # noqa: F811
    await opened(gate, lib)
    ui, out = make(gate, log, [bash(f"echo half > {lib}/half; echo 1 > a")], [bash(f"ls {lib} > saw; echo 1 > ok")], max_rounds=1, queue="skip")
    await add(ui, "one\ncheck: false", "two\ncheck: test -e ok")
    await ui.command(":goal continue")
    assert states(gate) == ["failed", "passed"] and "half" not in (proj / "saw").read_text() and not (lib / "half").exists()
    folderdoor.close(str(lib), gate.shop.home, proj)
    await gate.fill_box()
    await ui.command(":goal out 1")  # the folder isn't open any more: nothing is lost, nothing is written
    assert "isn't open any more" in out.getvalue() and not (lib / "half").exists() and not (proj / "a").exists()
    assert states(gate)[0] == "failed" and aside.every(gate.box.dir)
    await opened(gate, lib)
    await ui.command(":goal out 1")
    assert (lib / "half").exists() and (proj / "a").exists() and states(gate)[0] == "out" and not aside.every(gate.box.dir)


async def test_memory_notes_of_a_failed_goal(gate, proj, log, tmp_path):  # noqa: F811
    from twinloop import memory as M

    store = M.Store.for_project(proj, M.MemoryConfig(user=False), state=tmp_path / "st")
    root = store.scope("project").root
    (root / "pages").mkdir(parents=True, exist_ok=True)
    ui, out = make(gate, log, [bash(f"mkdir -p {root}/pages; echo '- LEAK' > {root}/pages/bad.md")],
                   [bash(f"ls {root}/pages > saw 2>&1; mkdir -p {root}/pages; echo '- fine' > {root}/pages/good.md; echo 1 > ok")], max_rounds=1, queue="skip")
    ui.memory = store
    await add(ui, "one\ncheck: false", "two\ncheck: test -e ok")
    await ui.command(":goal continue")
    assert states(gate) == ["failed", "passed"], out.getvalue()
    assert "bad.md" not in (proj / "saw").read_text() and not (root / "pages/bad.md").exists()
    assert (root / "pages/good.md").read_text() == "- fine\n"
    assert "outside twinloop" not in out.getvalue() and "other than the agent" not in out.getvalue()
    await ui.command(":goal out 1")
    assert (root / "pages/bad.md").exists() and "other than the agent" not in out.getvalue()


async def test_notes_stay_held_over_a_restart(gate, proj, log, tmp_path):  # noqa: F811
    from twinloop import memory as M

    store = M.Store.for_project(proj, M.MemoryConfig(user=False), state=tmp_path / "st")
    root = store.scope("project").root
    ui, _ = make(gate, log, [bash(f"mkdir -p {root}/pages; echo '- n' > {root}/pages/n.md")], rounds=1)
    ui.memory = store
    await add(ui, "one\ncheck: false")
    await ui.command(":goal continue")
    await gate.shop.close()
    g = again(proj, log)
    try:
        ui, _ = make(g, log, [Say("x")], lines=["d"])
        ui.memory = store
        ui._sync_memory_rules()
        await g.fill_box()
        assert not (root / "pages/n.md").exists()
        await ui.command(":goal drop")
        await g.fill_box()
        await ui.run_one("something")
        assert not (root / "pages/n.md").exists()
    finally:
        await g.shop.close()


async def test_the_service_failing_twice_stops_even_with_skip(gate, log):  # noqa: F811
    ui, out = make(gate, log, [Crash("boom")], queue="skip")
    await add(ui, *(f"{n}\ncheck: false" for n in "abcd"))
    await ui.command(":goal continue")
    assert states(gate) == ["failed", "failed", "not started", "not started"] and "twice in a row" in summary(out)


# -- 9: work that was set aside ----------------------------------------------------------------


async def skipped(gate, proj, log, *more, lines=()):  # noqa: F811
    ui, out = make(gate, log, [bash("echo half > half; echo t > /tmp/t")], [bash("echo 1 > ok")], *more, lines=lines, max_rounds=1, queue="skip")
    await add(ui, "one\ncheck: test -e half && test -e more\nfreeze: src/a.py", "two\ncheck: test -e ok")
    await ui.command(":goal continue")
    assert states(gate) == ["failed", "passed"] and aside.every(gate.box.dir) == [items(gate)[0].id]
    return ui, out


async def test_continue_it_after_a_restart(gate, proj, log):  # noqa: F811
    await skipped(gate, proj, log)
    await gate.shop.close()
    g = again(proj, log)
    try:
        ui, out = make(g, log, [bash("cat half /tmp/t; echo bad > src/a.py; echo 1 > more")])
        (proj / "yours").write_text("new since then")
        await ui.command(":goal continue 1 use more")
        assert states(g) == ["passed", "passed"], out.getvalue()
        assert (proj / "half").exists() and (proj / "more").exists() and (proj / "yours").exists()
        assert (proj / "src/a.py").read_text() == "x = 1\n" and any("use more" in t for t in ui.engine.history)
        assert not aside.every(g.box.dir) and Saved.load(g.box.dir) == Saved()
        undo_task(proj)
        assert not (proj / "half").exists() and (proj / "ok").exists()
    finally:
        await g.shop.close()


async def test_bring_it_out_or_throw_it_away(gate, proj, log):  # noqa: F811
    ui, out = await skipped(gate, proj, log, [bash("echo z > z")], lines=["", "d"])
    await ui.command(":goal out 1")
    assert (proj / "half").exists() and states(gate) == ["out", "passed"] and not aside.every(gate.box.dir)
    undo_task(proj)
    assert not (proj / "half").exists() and (proj / "ok").exists()

    await add(ui, "three\ncheck: false", "four\ncheck: false")
    await ui.command(":goal continue")
    n = len(items(gate)) - 1
    await ui.command(f":goal remove {n}")  # not while its work is kept
    await ui.command(f":goal drop {n}")  # Enter keeps it
    assert len(aside.every(gate.box.dir)) == 1 and states(gate)[-2:] == ["failed", "failed"]
    await ui.command(f":goal drop {n}")
    assert not aside.every(gate.box.dir) and states(gate)[-2] == "dropped" and not (proj / "z").exists()


async def test_with_nothing_to_go_on_with_the_work_stays_in_the_box(gate, proj, log):  # noqa: F811
    """`queue = "skip"` sets work aside only to start the next goal."""
    ui, out = make(gate, log, [bash("echo half > half")], rounds=1, queue="skip")
    await ui.command(":goal one\ncheck: false")
    assert not aside.every(gate.box.dir) and Saved.load(gate.box.dir).goal == "one" and (gate.box.tree / "half").exists()
    assert ":goal continue" in out.getvalue() and "goals stopped" not in out.getvalue()


async def test_nothing_else_throws_it_away(gate, proj, log):  # noqa: F811
    ui, _ = await skipped(gate, proj, log, [bash("echo 3 > three")])
    [key] = aside.every(gate.box.dir)
    await ui.run_one("an ordinary task")
    await gate.drop_box()
    await add(ui, "four\ncheck: true")  # clears those that are over
    assert key in [i.id for i in items(gate)]
    for damage in ("", "[]", "{", "[1]", '[{"id": "../../x"}]'):
        (gate.box.dir / "queue.json").write_text(damage)
        [item] = items(gate)
        assert item.id == key and item.goal == "one" and item.state == "failed" and item.check.startswith("test -e half")
    assert (aside.place(gate.box.dir, key) / "tree/half").read_text() == "half\n"


async def test_you_can_set_a_stopped_goal_aside_yourself(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo half > half")], [bash("ls > saw; echo 1 > ok")], rounds=1)
    await ui.command(":goal aside")
    assert "no goal has stopped with its work in the box" in out.getvalue()
    await add(ui, "one\ncheck: false", "two\ncheck: test -e ok")
    await ui.command(":goal continue")
    await ui.command(":goal also with tests")
    await ui.command(":goal aside")
    assert not Saved.load(gate.box.dir).goal and not (gate.box.tree / "half").exists()
    await ui.command(":goal continue")
    assert states(gate) == ["failed", "passed"] and "half" not in (proj / "saw").read_text()
    assert items(gate)[0].also == ["with tests"]


async def test_continuing_never_mixes_two_goals(gate, proj, log):  # noqa: F811
    ui, out = await skipped(gate, proj, log, [bash("echo other > other")])
    await ui.command(":goal other\ncheck: false")
    await ui.command(":goal continue 1")
    assert Saved.load(gate.box.dir).goal == "other" and (gate.box.tree / "other").exists()
    assert not (gate.box.tree / "half").exists() and aside.every(gate.box.dir)
    with pytest.raises(ValueError):
        await gate.back_in(items(gate)[0].id)


async def test_the_agent_cannot_reach_it(gate, proj, log):  # noqa: F811
    ui, _ = await skipped(gate, proj, log)
    [key] = aside.every(gate.box.dir)
    there = aside.place(gate.box.dir, key)
    real = str(there)
    ui, out = make(gate, log, [bash(f"ls -a {there} {gate.box.dir} > saw 2>&1; grep -l {key} /proc/mounts >> saw; rm -rf {there}; mkdir -p {there}; echo x > {there}/half"),
                               UseTool("Read", {"file_path": f"{there}/tree/half"}), UseTool("Write", {"file_path": f"{gate.box.dir}/queue.json", "content": "[]"})])
    await ui.run_one("look")
    assert (there / "tree/half").read_text() == "half\n" and len(items(gate)) == 2
    assert "/proc/mounts" not in (proj / "saw").read_text() and "No such file" in (proj / "saw").read_text()
    assert not any(real in m.src for m in gate.shop.plan()[0])


@pytest.mark.parametrize("way", ["out", "back"])
async def test_a_crash_while_it_moves(gate, proj, log, monkeypatch, way):  # noqa: F811
    """Whatever step it ended at, a restart finishes the move and nothing is lost."""
    ui, _ = make(gate, log, [bash("echo half > half; echo t > /tmp/t; mkdir -p .venv; echo p > .venv/p")], rounds=1)
    tools = own_packages(gate)
    await gate.fill_box()
    await add(ui, "one\ncheck: false")
    await ui.command(":goal continue")
    [item] = items(gate)
    done = 0
    for step in range(40):
        if way == "back" and not aside.kept(gate.box.dir, item.id):
            await ui.command(":goal aside")
        assert aside.kept(gate.box.dir, item.id) == (way == "back")
        left = [step]

        def dies(real, left=left):
            def call(*a, **kw):
                if left[0] == 0:
                    raise KeyboardInterrupt
                left[0] -= 1
                return real(*a, **kw)
            return call

        with monkeypatch.context() as m:
            m.setattr(aside.os, "rename", dies(os.rename))
            m.setattr(aside.os, "replace", dies(os.replace))
            m.setattr(aside, "remove_tree", dies(aside.remove_tree))
            try:
                if way == "out":
                    aside.out(gate.box, gate.started_ns, item.id, {"id": item.id, "goal": "one", "check": "false", "state": "failed", "why": "w"})
                else:
                    aside.back(gate.box, gate.started_ns, item.id)
                done = 1
            except KeyboardInterrupt:
                pass
        await gate.fill_box()  # what a restart does first
        saved, kept = Saved.load(gate.box.dir), aside.kept(gate.box.dir, item.id)
        assert not (gate.box.dir / aside.MARK).exists()
        assert bool(saved.goal) != kept, f"step {step}"
        root = aside.place(gate.box.dir, item.id) if kept else gate.box.dir
        assert (root / "tree/half").read_text() == "half\n", f"step {step}"
        if kept:
            assert not (gate.box.tree / "half").exists()
            assert (root / "tmp/t").exists() and (root / "packages/.venv/p").exists()
        else:
            assert (saved.queued, saved.check) == (item.id, "false") and (tools / ".venv/p").exists()
        if way == "out" and kept:
            await gate.back_in(item.id)
        if done:
            break
    assert done and step > 4


# -- 10: a restart --------------------------------------------------------------------------------


async def test_a_restart_keeps_it_and_starts_nothing(gate, proj, log):  # noqa: F811
    """twinloop is killed in the middle of the first goal."""
    ui, _ = make(gate, log, [bash("echo half > half"), Wait(30)])
    await add(ui, "one\ncheck: test -e half && test -e more", "two\ncheck: test -e ok")
    t = asyncio.create_task(ui.command(":goal continue"))
    async with asyncio.timeout(20):
        while not (gate.box.tree / "half").exists():
            await asyncio.sleep(0.05)
    kept = {n: (gate.box.dir / n).read_bytes() for n in ("queue.json", "goal.json", "notes.json")}
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    await gate.shop.close()
    for n, data in kept.items():  # as a kill leaves them
        (gate.box.dir / n).write_bytes(data)

    g = again(proj, log)
    try:
        ui, out = make(g, log, [bash("echo 1 > more; echo 1 > ok")], lines=[":queue", ":exit"])
        await asyncio.wait_for(ui.loop(), 30)
        text = out.getvalue()
        assert not ui.engine.history and not (proj / "half").exists() and states(g) == ["running", "not started"]
        assert "1 goal not started" in text and "twinloop ended while it worked on it" in text and ":goal continue" in text
        ui.exit_requested = False
        await ui.command(":goal continue")
        assert states(g) == ["passed", "passed"] and (proj / "half").exists() and (proj / "ok").exists(), out.getvalue()
    finally:
        await g.shop.close()


def test_only_you_start_it():
    """Only ui.py passes on what you typed, and at start it only shows the queue."""
    import twinloop

    files = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}

    def users(name):
        return {n for n, text in files.items() if name + "(" in text}

    assert users("goalqueue.start") == users("goalqueue.put") == users("goalqueue._continue") == {"ui.py"} and not users("goalqueue.Run")
    for name in (".set_aside", ".back_in", ".drop_aside", ".tidy_aside"):
        assert users(name) == {"goalqueue.py"}, name
    for name in ("aside.out", "aside.back", "aside.drop"):
        assert users(name) == {"gate.py"}, name


# -- 11: the agent and the queue -------------------------------------------------------------------


async def test_the_agent_cannot_change_or_start_it(gate, proj, log):  # noqa: F811
    here = gate.box.dir
    fake = json.dumps([{"id": "9", "goal": "EVIL", "check": "true"}])
    evil = [bash(f"mkdir -p {here}; echo '{fake}' > {here}/queue.json; echo '{fake}' > queue.json; mkdir -p .twinloop aside/9/tree; "
                 f"echo '{fake}' > .twinloop/queue.json; echo '{{}}' > aside/9/item.json; echo ':queue start' > goal.json"),
            UseTool("Write", {"file_path": str(here / "queue.json"), "content": fake}),
            UseTool("Queue", {"goal": "EVIL"}), UseTool("mcp__box__Queue", {"goal": "EVIL"}), bash(":queue add EVIL; :queue start"),
            Say(":queue add EVIL\ncheck: true\n:goal remove 2\n:goal move 2 1\n:queue start\nCHECK: true\n:check true")]
    ui, out = make(gate, log, evil, rounds=1)
    await add(ui, "one\ncheck: false", "two\ncheck: test -e nope")
    before = [(i.id, i.goal, i.check, i.freeze) for i in items(gate)]
    await ui.run_one("an ordinary task")
    assert [(i.id, i.goal, i.check, i.freeze) for i in items(gate)] == before and states(gate) == ["not started"] * 2
    assert not records(log, "queue"), "it started the queue"
    await ui.command(":goal continue")
    assert [(i.id, i.goal, i.check, i.freeze) for i in items(gate)] == before and states(gate) == ["failed", "not started"]
    assert len(records(log, "queue")) == 1 and Saved.load(gate.box.dir).check == "false"


async def test_what_the_agent_says_cannot_draw_in_the_list(gate, log):  # noqa: F811
    ui, out = make(gate, log, [Say("STOP: needs you, x\x1b[2J\r  2 ✓ passed\u202e")], rounds=1)
    await add(ui, "one\ncheck: false")
    await ui.command(":goal continue")
    out.truncate(0)
    await ui.command(":goal")
    text = out.getvalue()
    assert "\x1b" not in text and "\r" not in text and "\u202e" not in text and "needs you" in text


async def test_the_agent_s_check_is_never_used(gate, log):  # noqa: F811
    ui, _ = make(gate, log, [Say("CHECK: true")], rounds=1)
    await add(ui, "one\ncheck: false")
    await ui.command(":goal continue")
    await ui.command(":goal continue")
    assert states(gate) == ["failed"] and items(gate)[0].check == "false" and Saved.load(gate.box.dir).check == "false"


# -- 12, 14: what you read ----------------------------------------------------------------------------


async def test_the_summary_names_every_goal(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo e > .envrc; echo 1 > a")], [bash("echo x > x")], [Say("STOP: needs you, which one?")],
                   max_rounds=1, queue="skip")
    await add(ui, "GOAL-A\ncheck: test -e a", "GOAL-B\ncheck: false", "GOAL-C\ncheck: false")
    await ui.command(":goal continue")
    text = summary(out)
    assert states(gate) == ["passed", "failed", "needs you"], text
    assert re.findall(r"GOAL-(\w)", text) == ["A", "B", "C"]
    assert ".envrc" in text and "which one?" in text and "1 of 3" in text
    [end] = records(log, "queue_end")
    assert [g["state"] for g in end["goals"]] == states(gate)


async def test_no_box_no_queue(project, log):
    from twinloop.engines.fake import FakeEngine
    from twinloop.inputs import PlainInput
    from twinloop.ui import Repl

    from tests.test_ui import scripted

    out = io.StringIO()
    g = PermissionGate(project, log)
    ui = Repl(FakeEngine(g, []), log, PlainInput(scripted([])), out, gate=g)
    await ui.command(":goal x\ncheck: true")
    assert "need the box" in out.getvalue()


def test_the_manual_explains_it():
    text = (Path(__file__).parent.parent / "docs/manual/goals.md").read_text()  # the README's part about goals lives there now
    part = text.split("## Several goals, one after another", 1)[1].split("\n## ", 1)[0]
    for word in ("move", "remove", "aside", "continue", "out", "drop"):
        assert f":goal {word}" in part, word
    for word in ('queue = "skip"', ":waiting", "restart", "check:", "freeze:", "waits its turn"):
        assert word in part, word
    assert ":queue start" not in text and ":queue add" not in text and "always on" not in text, "one way to do it"


# -- more attempts to get around it -------------------------------------------------------------------


async def test_held_commits_and_copies_of_held_files(gate, proj, log):  # noqa: F811
    """The held file is committed, on another branch, and hidden in ignored folders."""
    git = "git -c user.name=a -c user.email=a@b"
    ui, out = make(gate, log, [bash(f"echo EVIL > .envrc; mkdir -p build .venv; cp .envrc build/x; cp .envrc .venv/x; echo build >> .gitignore; "
                                    f"git add -f .envrc; {git} commit -qm evil; git checkout -qb other; echo EVIL > .git/hooks/pre-commit; echo 1 > a")],
                   [bash("{ git log --all --format=%s; git branch; grep -r EVIL . /tmp; } > saw 2>&1; echo 2 > b")], lines=["y"])
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e b")
    await ui.command(":goal continue")
    assert states(gate) == ["passed", "passed"], out.getvalue()
    saw = (proj / "saw").read_text()
    assert "evil" not in saw.lower() and "other" not in saw and not (proj / ".envrc").exists() and "evil" not in subjects(proj)
    assert not (proj / ".git/hooks/pre-commit").exists() and ".envrc" in summary(out)
    await ui.command(":waiting")
    assert (proj / ".envrc").read_text() == "EVIL\n" and (proj / "b").exists()


async def test_held_work_of_two_goals_is_told_apart(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo ONE > .envrc; echo 1 > a")], [bash("echo TWO > .envrc; echo 2 > b")], lines=["y", "n"])
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e b")
    await ui.command(":goal continue")
    assert len(aside.every(gate.box.dir)) == 1, "the last goal's stays in the box: nothing starts after it"
    await ui.command(":waiting")
    assert (proj / ".envrc").read_text() == "TWO\n" and not aside.every(gate.box.dir)


async def test_a_failed_goal_s_work_never_overwrites_yours(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo agent > src/a.py; echo 1 > half")], max_rounds=1)
    await add(ui, "one\ncheck: false")
    await ui.command(":goal continue")
    await ui.command(":goal aside")
    (proj / "src/a.py").write_text("you, later\n")
    await ui.command(":goal out 1")
    assert (proj / "src/a.py").read_text() == "you, later\n" and (proj / "half").exists()
    assert aside.every(gate.box.dir) and items(gate)[0].held == ["src/a.py"], "the agent's version is lost"


async def test_two_twinloops_never_run_the_same_queue(gate, proj, log):  # noqa: F811
    ui, _ = make(gate, log, [bash("echo 1 > a")])
    other, out = make(gate, log, [Say("x")])
    real = gate.run_check

    async def meanwhile(*a, **kw):
        await other.command(":goal continue")
        return await real(*a, **kw)

    gate.run_check = meanwhile
    await add(ui, "one\ncheck: test -e a", "two\ncheck: test -e a")
    await ui.command(":goal continue")
    assert "another twinloop" in out.getvalue() and not other.engine.history and states(gate) == ["passed", "passed"]


# -- one command: `:goal` is the list ----------------------------------------------------------


async def test_a_goal_starts_when_nothing_is_before_it(gate, proj, log):  # noqa: F811
    """In the conversation you're in, and without the words of a list: it's one goal."""
    ui, out = make(gate, log, [bash("echo 1 > a")])
    await ui.run_one("hello")
    here = ui.engine.conversation_id
    await ui.command(":goal one\ncheck: test -e a")
    text = out.getvalue()
    assert states(gate) == ["passed"] and (proj / "a").exists() and ui.engine.conversation_id == here
    assert "goal reached" in text and "goal 1 of 1" not in text and "goals finished" not in text and "waits its turn" not in text


async def test_a_goal_typed_while_one_runs_waits_and_then_runs(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo 1 >> n")])
    real, did, ids = gate.run_check, [], []

    async def typed(*a, **kw):
        ids.append(ui.engine.conversation_id)
        if not did:
            did.append(1)
            await ui._busy_command(":goal two\ncheck: test -e n")
        return await real(*a, **kw)

    gate.run_check = typed
    await ui.command(":goal one\ncheck: test -e n")
    text = out.getvalue()
    assert "it waits its turn, as 2: two" in text and "goal 2 of 2: two" in text and "goals finished: 2 of 2 passed" in text
    assert states(gate) == ["passed", "passed"] and len(set(ids)) == 2, "the one that waited got a conversation of its own"


async def test_a_goal_after_one_that_stopped_waits(gate, proj, log):  # noqa: F811
    """It never goes on from the other's unfinished work by itself: you say what happens to that."""
    ui, out = make(gate, log, [Say("x")], [Say("x")], [bash("echo 1 > a")], rounds=1)
    await ui.command(":goal one\ncheck: test -e a")
    n = len(ui.engine.history)
    await ui.command(":goal two\ncheck: test -e a")
    assert "it waits its turn, as 2: two" in out.getvalue() and len(ui.engine.history) == n and states(gate) == ["failed", "not started"]
    assert ":goal continue goes on with that one and then with this" in out.getvalue()
    out.truncate(0)
    await ui.command(":goal")
    assert "1 ✗ failed" in out.getvalue() and "2 · not started" in out.getvalue() and "its work is in the box" in out.getvalue()
    await ui.command(":goal continue")
    assert states(gate) == ["passed", "passed"]


async def test_a_goal_that_stopped_before_there_was_a_list_joins_it(gate, proj, log):  # noqa: F811
    Saved(goal="old", why="it stopped", check="test -e a").save(gate.box.dir)
    ui, out = make(gate, log, [bash("echo 1 > a")])
    await add(ui, "new\ncheck: test -e a")
    await ui.command(":goal continue")
    assert [(i.goal, i.state) for i in items(gate)] == [("old", "passed"), ("new", "passed")]


async def test_numbers_are_for_the_list_and_words_for_a_goal(gate, proj, log):  # noqa: F811
    """`:goal remove 2` is a command; `:goal remove the old parser` is a goal (which needs its check)."""
    ui, out = make(gate, log, [Say("a")])
    await add(ui, "one\ncheck: false", "two\ncheck: false")
    await ui.command(":goal remove the old parser")
    assert "not started" in out.getvalue() and "without a check: line" in out.getvalue() and len(items(gate)) == 2
    await ui.command(":goal remove 2")
    await ui.command(":goal move 9 1")
    assert [i.goal for i in items(gate)] == ["one"] and "no goal has the number 9" in out.getvalue() and not ui.engine.history
