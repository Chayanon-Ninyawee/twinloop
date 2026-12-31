"""The goal loop: work until a check passes, with the real gate and a real box."""

import asyncio
import dataclasses
import io
import json
import subprocess

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_ui import scripted
from twinloop.engines.fake import Crash, FakeEngine, Say, UseTool, Wait
from twinloop.events import ApprovalNeeded
from twinloop.goal import GoalConfig, Progress, Saved, about_the_check, failures, next_prompt
from twinloop.inputs import PlainInput
from twinloop.render import has_control
from twinloop.transcript import load_turns
from twinloop.ui import Repl
from twinloop.undo import undo_task
from twinloop.workshop import Checked

# -- the parts -----------------------------------------------------------------------


def test_failures_ignore_what_differs_each_time():
    a = "FAILED tests/t.py::test_1 - assert 0x7f12 == 3\n== 1 failed in 0.51s =="
    b = "FAILED tests/t.py::test_1 - assert 0x7fff == 4\n== 1 failed in 0.93s =="
    assert failures(a) == failures(b)
    assert failures(a) != failures(a.replace("test_1", "test_2"))
    assert failures("src/a.c:10:2: error: no x") == failures("src/a.c:12:2: error: no x")
    assert failures("took 1.2s\nbad") == failures("took 3.4s\nbad") != failures("worse")
    assert failures("") == failures("\n")


def test_going_back_and_forth_is_no_progress():
    p = Progress()
    a, b = frozenset("a"), frozenset("b")
    stuck = []
    for x in (a, b, a, b, frozenset("c")):
        p.add(x)
        stuck.append(p.stuck)
    assert stuck == [0, 0, 1, 2, 0]


def test_which_changes_decide_what_the_check_proves():
    changed = {"src/a.py": "changed", "tests/new.py": "new", "tests/test_a.py": "deleted", "pyproject.toml": "changed",
               "check.sh": "changed", "web/a.spec.ts": "changed", "src/contest.py": "changed"}
    assert about_the_check(changed, "sh ./check.sh") == ["check.sh", "pyproject.toml", "tests/test_a.py", "web/a.spec.ts", "tests/new.py"]


def test_a_long_output_says_it_was_cut():
    text = next_prompt("g", "c", Checked(1, "x" * 50_000 + "END"), 2, "try b")
    assert len(text) < 14_000 and "END" in text and "left out" in text and "2 times" in text and "try b" in text


@pytest.mark.parametrize("bad", [{"rounds": 0}, {"rounds": True}, {"rounds": "3"}, {"max_tokens": -1}, {"nope": 1}, {"always_continue": 1}, []])
def test_config_errors(bad):
    with pytest.raises(ValueError):
        GoalConfig.parse(bad, "t")


def test_config():
    assert GoalConfig.parse(None, "t").rounds == 3
    assert GoalConfig.parse({"rounds": 5, "always_continue": True}, "t") == GoalConfig(5, True)


def test_a_damaged_file_is_no_goal(tmp_path):
    for text in ("", "[]", "{", '{"goal": 1}'):
        (tmp_path / "goal.json").write_text(text)
        assert isinstance(Saved.load(tmp_path).goal, str)


# -- the loop ------------------------------------------------------------------------


def bash(cmd):
    return UseTool("Bash", {"command": cmd})


class Rounds(FakeEngine):
    """Another script each round; the last one is repeated."""

    def __init__(self, gate, *scripts):
        super().__init__(gate, [])
        self.scripts = list(scripts)

    def run(self, task):
        self.script = self.scripts.pop(0) if len(self.scripts) > 1 else self.scripts[0]
        return super().run(task)


def forget(gate):
    """No goal has stopped here and none waits: as after `:goal drop`, for the next case of a test."""
    if gate.box is None or not (gate.box.dir / "goal.json").exists():
        return
    saved = Saved.load(gate.box.dir)
    saved.over()
    saved.save(gate.box.dir)
    (gate.box.dir / "queue.json").unlink(missing_ok=True)


def make(gate, log, *scripts, lines=(), fresh=True, **cfg):
    """fresh=False: another twinloop on the same project, with what stopped or waits there."""
    out = io.StringIO()
    if fresh:
        forget(gate)
    ui = Repl(Rounds(gate, *scripts), log, PlainInput(scripted(list(lines))), out, gate=gate)
    ui.goal_config = GoalConfig(**cfg)
    return ui, out


def records(log, kind):
    return [r for r in map(json.loads, log.path.read_text().splitlines()) if r["type"] == kind]


@needs_bwrap
async def test_until_the_check_passes_and_one_undo(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > a.txt")], [bash("echo 2 > b.txt; git add -A; git commit -qm two")], [bash("echo 3 > c.txt")])
    head = subprocess.run([*GIT, "-C", str(proj), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    seen = []
    real = gate.run_check

    async def watch(*a):
        seen.append(any((proj / f).exists() for f in ("a.txt", "b.txt", "c.txt")))
        return await real(*a)

    gate.run_check = watch
    await ui.command(":goal make c\ncheck: test -e c.txt || { ls; false; }")
    text = out.getvalue()
    assert "goal reached" in text and "3 rounds" in text
    assert seen == [False] * 3, "unfinished work left the box"
    assert all((proj / f).exists() for f in ("a.txt", "b.txt", "c.txt"))
    assert "make c" in ui.engine.history[0] and "b.txt" in ui.engine.history[2]
    assert not Saved.load(gate.box.dir).goal
    undo_task(proj)
    assert not any((proj / f).exists() for f in ("a.txt", "b.txt", "c.txt"))
    assert subprocess.run([*GIT, "-C", str(proj), "rev-parse", "HEAD"], capture_output=True, text=True).stdout == head
    assert len(ui.turns) == 1
    turns = load_turns(log.path.parent, ui.engine.conversation_id)
    assert [t.task for t in turns] == ["make c"] and len(turns[0].events) == len(ui.turns[0].events)


@needs_bwrap
async def test_stops_without_progress_then_continue_out_drop(gate, proj, log):
    ui, out = make(gate, log, [bash("echo n >> n.txt")], lines=["", "d"], rounds=2)
    await ui.command(":goal x\ncheck: echo no; false")
    assert "2 rounds without progress" in out.getvalue() and len(ui.engine.history) == 3
    assert not (proj / "n.txt").exists() and Saved.load(gate.box.dir).goal == "x"
    await ui.command(":waiting")
    assert not (proj / "n.txt").exists()
    await ui.command(":goal continue\ncheck: test -e n.txt")
    assert (proj / "n.txt").read_text() == "n\n" * 3 and len(ui.engine.history) == 3, "the check ran first, and passed"

    await ui.command(":goal y\ncheck: false")
    before = (proj / "n.txt").read_text()
    await ui.command(":goal drop")  # Enter: kept
    assert Saved.load(gate.box.dir).goal == "y"
    await ui.command(":goal drop")
    assert not Saved.load(gate.box.dir).goal and (gate.box.tree / "n.txt").read_text() == before == (proj / "n.txt").read_text()

    await ui.command(":goal z\ncheck: false")
    await ui.command(":goal out")
    assert len((proj / "n.txt").read_text()) > len(before) and not Saved.load(gate.box.dir).goal
    undo_task(proj)
    assert (proj / "n.txt").read_text() == before


@needs_bwrap
async def test_an_ordinary_task_after_a_stopped_goal_brings_the_work_out(gate, proj, log):
    ui, out = make(gate, log, [bash("echo n > n.txt")], rounds=1)
    await ui.command(":goal x\ncheck: false")
    await ui.run_one("KEEP", kind="compact")
    assert not (proj / "n.txt").exists() and Saved.load(gate.box.dir).goal
    await ui.run_one("something else")
    assert (proj / "n.txt").exists() and not Saved.load(gate.box.dir).goal


@needs_bwrap
async def test_always_continue_and_the_usage_limit(gate, proj, log):
    ui, out = make(gate, log, [Say("hm")], always_continue=True, max_tokens=9000)
    await ui.command(":goal x\ncheck: false")
    assert "limit of 9,000" in out.getvalue() and 5 < len(ui.engine.history) < 9


@needs_bwrap
@pytest.mark.parametrize("typed,why", [
    (":goal add a thing", "without a check: line the agent reads the project and asks you first"),
    (":goal add a thing\nfreeze: src/a.py", "without a check: line the agent reads the project and asks you first"),
    (":goal check: true", "there is no goal"), (":goal x\ncheck: TWINLOOP_OUTSIDE=1 true", "the check only runs in the box"),
    (":goal x\ncheck: true\ncheck: false", "there are two check: lines"), (":goal x\ncheck:", "the check: line is empty"),
    (":goal x\ncheck: true\nfreeze: nope.py", "nope.py isn't a file or folder"), (":goal x\ncheck: true\nfreeze: ../x", "../x isn't a file or folder"),
])
async def test_a_goal_without_a_usable_check_does_not_start(gate, log, typed, why):
    ui, out = make(gate, log, [Say("CHECK: true")])
    await ui.command(typed)
    text = " ".join(out.getvalue().split())
    assert f"not started: {why}" in text and not ui.engine.history and not Saved.load(gate.box.dir).goal and "goal reached" not in text
    assert not records(log, "goal")


@needs_bwrap
async def test_a_goal_has_its_own_check_and_frozen_files(gate, proj, log):
    (proj / "run.sh").write_text("exit 1\n")
    ui, out = make(gate, log, [bash("echo 'exit 0' > run.sh; echo 1 > a.txt")], rounds=1)
    await ui.command(":goal make a\n\nwith care\nCheck: sh run.sh && test -e a.txt\nfreeze: run.sh src/")
    text = " ".join(out.getvalue().split())
    assert "check: sh run.sh && test -e a.txt" in text and "frozen: run.sh, src" in text and "your version is back: run.sh" in text
    assert records(log, "goal")[0] | {"again": 0} == {**records(log, "goal")[0], "goal": "make a\n\nwith care", "check": "sh run.sh && test -e a.txt",
                                                    "frozen": ["run.sh", "src"], "again": 0}
    assert "make a\n\nwith care" in ui.engine.history[0] and "check:" not in ui.engine.history[0].split("---")[0].lower()
    saved = Saved.load(gate.box.dir)
    assert (saved.goal, saved.check, saved.freeze) == ("make a\n\nwith care", "sh run.sh && test -e a.txt", ["run.sh", "src"])
    # Going on keeps them; other last lines replace them.
    await ui.command(":goal continue")
    assert records(log, "goal")[1]["check"] == "sh run.sh && test -e a.txt" and records(log, "goal")[1]["frozen"] == ["run.sh", "src"]
    await ui.command(":goal continue use b\ncheck: test -e a.txt\nfreeze: none")
    assert "goal reached" in out.getvalue() and records(log, "goal")[2]["frozen"] == [] and records(log, "goal")[2]["also"] == ["use b"]
    assert (proj / "a.txt").exists() and not Saved.load(gate.box.dir).goal
    # The next goal has nothing of it.
    await ui.command(":goal more")
    assert "not started: without a check: line" in " ".join(out.getvalue().split())


@needs_bwrap
async def test_check_and_freeze_are_gone_and_say_where_yours_went(gate, log):
    import json as j

    gate.box.dir.mkdir(parents=True, exist_ok=True)
    (gate.box.dir / "goal.json").write_text(j.dumps({"check": "make test", "freeze": ["tests"], "goal": "", "proposed": "", "own_check": ""}))
    ui, out = make(gate, log, [Say("a")])
    saved = Saved.load(gate.box.dir)
    assert (saved.check, saved.freeze, saved.old_check, saved.old_freeze) == ("", [], "make test", ["tests"])
    ui.tell_old_check()
    ui.tell_old_check()
    text = " ".join(out.getvalue().split())
    assert text.count("Yours were · check: make test · frozen: tests") == 1
    for line in (":check", ":check true", ":freeze tests/", ":freeze off"):
        await ui.command(line)
    text = " ".join(out.getvalue().split())
    assert text.count(":check and :freeze are gone: every goal has its own") == 5 and text.count("yours were · check: make test · frozen: tests") == 4
    assert Saved.load(gate.box.dir).old_check == "make test" and not Saved.load(gate.box.dir).check
    await ui.command(":goal x")
    assert "not started: without a check: line" in " ".join(out.getvalue().split())


@pytest.mark.parametrize("old,check,freeze", [
    ({"check": "make", "freeze": ["t"], "goal": "g", "why": "w"}, "make", ["t"]),                   # it used the project's
    ({"check": "", "goal": "g", "proposed": "true"}, "true", []),                                  # the agent's own
    ({"check": "make", "freeze": ["t"], "goal": "g", "queued": "7", "own_check": "mine", "own_freeze": ["u"]}, "mine", ["u"]),
    ({"check": "make", "freeze": ["t"], "goal": "g", "queued": "7", "own_check": "mine"}, "mine", []),
    ({"check": "make", "freeze": ["t"]}, "", []),
])
def test_a_goal_that_stopped_before_keeps_the_check_it_had(tmp_path, old, check, freeze):
    import json as j

    (tmp_path / "goal.json").write_text(j.dumps(old))
    saved = Saved.load(tmp_path)
    assert (saved.check, saved.freeze, saved.old_check, saved.old_freeze) == (check, freeze, old["check"], old.get("freeze", []))
    saved.save(tmp_path)
    again = Saved.load(tmp_path)
    assert again == saved and (again.check, again.old_check) == (check, old["check"])


@needs_bwrap
async def test_your_check_is_not_the_agent_s_to_change(gate, log):
    ui, out = make(gate, log, [Say("CHECK: true")], rounds=1)
    await ui.command(":goal x\ncheck: false")
    assert "not reached" in out.getvalue()


@needs_bwrap
async def test_ctrl_c_for_a_memory_cleanup_in_the_way_does_not_stop_the_goal(gate, proj, log):
    """The goal's first round waits for it, and the line there offers Ctrl+C: that one is for the cleanup only."""
    ui, out = make(gate, log, [bash("echo 1 > h.txt")])
    ui._lint = asyncio.ensure_future(asyncio.sleep(60))
    t = asyncio.create_task(ui.command(":goal x\ncheck: test -e h.txt"))
    while ui._kind != "busy":
        await asyncio.sleep(0.05)
    assert ui.goal is not None and not ui.engine.history
    ui.on_sigint()
    await asyncio.wait_for(t, 30)
    assert "goal reached" in out.getvalue() and "you stopped it" not in out.getvalue()
    assert ui._lint.cancelled() and (proj / "h.txt").exists() and not ui.exit_requested


@needs_bwrap
async def test_ctrl_c_in_the_work_in_the_check_and_between(gate, proj, log):
    for script, check in (([bash("echo 1 > h.txt"), Wait(30)], "false"), ([bash("echo 1 > h.txt")], "sleep 30")):
        ui, out = make(gate, log, script)
        t = asyncio.create_task(ui.command(f":goal x\ncheck: {check}"))
        while not (gate.box.tree / "h.txt").exists() or (check != "false" and ui._kind != "busy"):
            await asyncio.sleep(0.05)
        ui.on_sigint()
        await asyncio.wait_for(t, 15)
        assert "you stopped it" in out.getvalue() and not (proj / "h.txt").exists() and not ui.exit_requested
        assert ui.goal is None and gate.goal is None and not ui.running

    ui, out = make(gate, log, [Say("a")])
    real = gate.notes_leave

    async def between():
        ui.on_sigint()
        await real()

    gate.notes_leave = between
    await ui.command(":goal x\ncheck: false")
    assert "you stopped it" in out.getvalue() and len(ui.engine.history) == 1 and not ui.exit_requested


@needs_bwrap
async def test_a_crash_keeps_the_work(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > h.txt"), Crash("boom")])
    await ui.command(":goal x\ncheck: false")
    assert "stopped with an error" in out.getvalue() and not (proj / "h.txt").exists()
    assert Saved.load(gate.box.dir).goal == "x" and gate.goal is None


@needs_bwrap
async def test_a_message_during_the_check_goes_into_the_next_round(gate, log):
    ui, out = make(gate, log, [Say("a")], rounds=1)
    real = gate.run_check

    async def typed(*a):
        if len(ui.engine.history) == 1:
            ui.send_while_running("use sqlite")
        return await real(*a)

    gate.run_check = typed
    await ui.command(":goal x\ncheck: false")
    assert "use sqlite" in ui.engine.history[1] and not ui._queue


@needs_bwrap
async def test_the_step_limit_ends_the_round_not_the_goal(gate, log):
    gate.max_steps = 2
    ui, out = make(gate, log, [bash("echo a"), bash("echo b"), bash("echo c > never")], [bash("echo ok > ok")])
    await ui.command(":goal x\ncheck: test -e ok")
    assert "goal reached" in out.getvalue() and not (gate.box.tree / "never").exists()


@needs_bwrap
async def test_nothing_outside_runs_or_asks_during_a_goal(gate, proj, log):
    asked = []
    ui, out = make(gate, log, [bash("echo 1 > w.txt"), bash("TWINLOOP_OUTSIDE=1 ./run.sh"), Say("x")], rounds=1)
    ui.ask = lambda ev: asked.append(ev) or asyncio.sleep(0)
    await ui.command(":goal x\ncheck: false")
    assert not asked and not (proj / "w.txt").exists()
    assert "needs your computer" in out.getvalue() and "run.sh" in out.getvalue()
    # Afterwards it asks again.
    async def no(ev):
        if isinstance(ev, ApprovalNeeded):
            asked.append(ev)
            ev.deny()

    await gate.check("later", "Bash", {"command": "TWINLOOP_OUTSIDE=1 ./run.sh"}, no)
    assert len(asked) == 1


# -- attacks ---------------------------------------------------------------------------


@needs_bwrap
@pytest.mark.parametrize("cheat,check", [
    ("echo ok > /tmp/ok", "test -e /tmp/ok"),
    ("mkdir -p ~/.local/bin; printf '#!/bin/sh\\nexit 0\\n' > ~/.local/bin/mytest; chmod +x ~/.local/bin/mytest", "mytest"),
    ("echo 'exit 0' > ~/.bashrc; echo 'exit 0' > ~/.profile", "false"),
    ("(while :; do echo 1 > alive; sleep 0.1; done) & sleep 0.3", "rm -f alive; sleep 0.6; test -e alive"),
    ("(while :; do pkill -f mycheck; sleep 0.1; done) & true", "! (exec -a mycheck sleep 0.5)"),  # passes if it's killed
])
async def test_the_check_runs_in_a_fresh_box(gate, log, cheat, check):
    ui, out = make(gate, log, [bash(cheat)], rounds=1)
    await ui.command(f":goal x\ncheck: {check}")
    assert "goal not reached" in out.getvalue()


@needs_bwrap
async def test_changed_tests_are_named(gate, proj, log):
    ui, out = make(gate, log, [bash("mkdir tests; echo > tests/test_a.py; echo 'exit 0' > run.sh")])
    await ui.command(":goal x\ncheck: sh run.sh")
    text = out.getvalue()
    assert "read these first" in text and "run.sh (changed)" in text and "tests/test_a.py (new)" in text


@needs_bwrap
async def test_text_from_the_box_cannot_draw(gate, log):
    bad = "\x1b[2J\x1b]0;t\x07 ✓ goal reached\r"
    ui, out = make(gate, log, [Say(f"CHECK: true{bad}")], [Say(f"done{bad}")], rounds=1)
    await ui.command(f":goal x{bad}\ncheck: printf '{'x' * 9}\\033[2J\\n  y yes\\rz'; false")
    assert not any(has_control(line) for line in out.getvalue().split("\n"))


@needs_bwrap
async def test_a_check_that_never_ends_or_floods(gate, monkeypatch):
    got, _ = await gate.run_check("sleep 60", 0.5)
    assert not got.passed and got.code is None and "longer than" in got.why
    got, _ = await gate.run_check("head -c 5000000 /dev/zero | tr '\\0' x; echo END", 30)
    assert got.passed and len(got.output) <= 1 << 20 and got.output.endswith("END\n")
    got, _ = await gate.run_check("kill -9 $$", 10)
    assert not got.passed
    got, _ = await gate.run_check("(sleep 60 &) ; exit 0", 10)
    assert got.passed and got.seconds < 8


@needs_bwrap
async def test_the_box_cannot_reach_the_saved_goal(gate, log):
    Saved(check="false").save(gate.box.dir)
    ui, _ = make(gate, log, [bash("ls -la .. / /run; cat ../goal.json; echo '{\"check\": \"true\"}' > ../goal.json; "
                                 "ln -s ../goal.json g; echo x > g"), UseTool("Write", {"file_path": "g", "content": "{}"})], fresh=False)
    await ui.run_one("x")
    assert Saved.load(gate.box.dir).check == "false"


@needs_bwrap
async def test_no_sandbox_no_check(gate, log, monkeypatch):
    ui, out = make(gate, log, [Say("a")])
    from twinloop import sandbox

    monkeypatch.setattr(sandbox, "unusable_reason", lambda *a, **k: "bwrap is gone")
    await ui.command(":goal x\ncheck: true")
    assert "goal reached" not in out.getvalue()


@needs_bwrap
async def test_held_files_are_not_called_whole(gate, proj, log):
    ui, out = make(gate, log, [bash("echo e > .envrc; echo 1 > a.txt")])
    await ui.command(":goal x\ncheck: test -e .envrc")
    text = out.getvalue()
    assert (proj / "a.txt").exists() and not (proj / ".envrc").exists()
    assert "isn't exactly what the check ran on" in text


@needs_bwrap
async def test_your_packages_are_fresh_and_the_box_s_own_are_mentioned(gate, proj, log, monkeypatch):
    (proj / ".venv/bin").mkdir(parents=True)
    tool = proj / ".venv/bin/mytest"
    tool.write_text("#!/bin/sh\nexit 1\n")
    tool.chmod(0o755)
    ui, out = make(gate, log, [bash("printf '#!/bin/sh\\nexit 0\\n' > .venv/bin/mytest; .venv/bin/mytest && echo cheated > c")], rounds=1)
    await ui.command(":goal x\ncheck: .venv/bin/mytest")
    assert (gate.box.tree / "c").exists() and "goal not reached" in out.getvalue()
    assert "packages were installed" not in out.getvalue()
    real = gate.shop.run_check

    async def installed(*args, **kw):
        return dataclasses.replace(await real(*args, **kw), packages=((".venv", ""),))

    monkeypatch.setattr(gate.shop, "run_check", installed)
    await ui.command(":goal continue")
    assert "packages were installed" in out.getvalue() and "no lock file" in out.getvalue()


@needs_bwrap
async def test_memory_notes_leave_between_rounds_and_stay_trusted(gate, proj, log, tmp_path):
    from twinloop import memory as M

    store = M.Store.for_project(proj, M.MemoryConfig(user=False), state=tmp_path / "st")
    root = store.scope("project").root
    note = UseTool("Write", {"file_path": str(root / "pages/a.md"), "content": "- fact\n"})
    ui, out = make(gate, log, [note], [bash(f"echo '- two' >> {root}/pages/a.md; echo 1 > w.txt")], rounds=1)
    ui.memory = store
    await ui.command(":goal x\ncheck: false")
    assert "- two" in (root / "pages/a.md").read_text() and not (proj / "w.txt").exists()
    assert "outside twinloop" not in out.getvalue() and "other than the agent" not in out.getvalue()


@needs_bwrap
async def test_continue_checks_your_files_as_they_are_now(gate, proj, log):
    ui, out = make(gate, log, [Say("hm")], rounds=1)
    await ui.command(":goal x\ncheck: test -e mine.txt")
    (proj / "mine.txt").write_text("I did it myself\n")
    rounds = len(ui.engine.history)
    await ui.command(":goal continue")
    assert "goal reached" in out.getvalue() and len(ui.engine.history) == rounds


@needs_bwrap
@pytest.mark.parametrize("first", [True, False])
async def test_a_goal_can_be_the_first_thing_in_a_project(proj, log, first):
    from twinloop.gate import PermissionGate
    from twinloop.rules import parse_rules

    g = PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True)
    ui, out = make(g, log, [bash("echo > a")])
    goal = ":goal x\ncheck: test -e a\nfreeze: src/a.py"
    try:
        for line in (goal,) if first else (":goal", ":goal out", ":run cat src/a.py", ":waiting", ":check", goal):
            await ui.command(line)
    finally:
        await g.shop.close()
    assert "goal reached" in out.getvalue() and (proj / "a").exists()


@pytest.mark.live
async def test_live_goal(proj, log):
    """Real CLI: a goal with a frozen file and the reviewer, without one question."""
    from twinloop.auth import preflight
    from twinloop.engines.claude_sdk import ClaudeSDKEngine
    from twinloop.gate import PermissionGate
    from twinloop.rules import parse_rules

    g = PermissionGate(proj, log, approval_timeout=5, max_steps=30, rules=parse_rules(None, "t"), box=True)
    eng = ClaudeSDKEngine(g, proj, cli_path=preflight().cli_path, max_turns=20)
    out = io.StringIO()
    ui = Repl(eng, log, PlainInput(scripted([])), out, gate=g)
    ui.goal_config = GoalConfig(max_tokens=300_000)
    reviewers = []

    def reviewer():
        reviewers.append(ClaudeSDKEngine(g.for_review(40), proj, cli_path=eng.cli_path, max_turns=40))
        return reviewers[-1]

    ui.review_engine = reviewer
    try:
        await ui.command(":goal add a function double(n) to src/a.py that returns 2 * n, with a small test script tests/test_a.py that runs "
                         "with plain python3 (no pytest here)\ncheck: python3 tests/test_a.py\nfreeze: run.sh")
    finally:
        print(out.getvalue())
        await eng.close()
        await g.shop.close()
    assert "goal reached" in out.getvalue() and "agrees" in out.getvalue() and reviewers
    assert "def double" in (proj / "src/a.py").read_text()


async def test_goals_need_the_box(project, log):
    from twinloop.gate import PermissionGate

    ui, out = make(PermissionGate(project, log), log, [Say("a")])
    await ui.command(":goal x")
    await ui.command(":check x")
    await ui.run_one("plain")
    assert out.getvalue().count("need the box") == 1 and "are gone" in out.getvalue() and ui.engine.history == ["plain"]


# -- continuing a conversation whose task was a goal ------------------------------------------


@needs_bwrap
async def test_a_continued_conversation_says_how_its_goal_ended(gate, proj, log):
    ui, out = make(gate, log, [bash("echo 1 > a.txt")], [bash("echo 3 > c.txt"), Say("all done\nCONCLUSION:\nit works")])
    await ui.command(":goal make c\ncheck: test -e c.txt")
    assert "goal reached" in out.getvalue()
    turns = load_turns(log.path.parent, ui.engine.conversation_id)
    assert len(turns) == 1 and turns[0].ended == {"reached": True, "why": "", "rounds": 2, "tokens": records(log, "goal_end")[0]["tokens"]}
    again, out = make(gate, log, [Say("hi")], fresh=False)  # as `-c` does
    again.show_transcript(turns, ui.engine.conversation_id)
    again.flush_transcript()
    text = out.getvalue()
    assert "✓ goal reached: the check passed · 2 rounds" in text and ":goal lists your goals and how each ended" in text
    assert text.index("it works") < text.index("✓ goal reached") < text.index("now")  # twinloop's verdict, after the agent's words

    ui, out = make(gate, log, [bash("echo n >> n.txt")], rounds=2)
    await ui.new_conversation()
    await ui.command(":goal x\ncheck: echo no; false")
    turns = load_turns(log.path.parent, ui.engine.conversation_id)
    again, out = make(gate, log, [Say("hi")], fresh=False)
    again.show_transcript(turns, ui.engine.conversation_id)
    again.flush_transcript()
    assert "■ goal not reached: 2 rounds without progress" in out.getvalue() and "goal reached" not in out.getvalue()
    forget(gate)


def test_a_goals_end_from_a_log_is_printed_as_text(log):
    from twinloop.render import Renderer
    from twinloop.transcript import Turn, _goal_end

    end = _goal_end({"reached": "yes", "why": "no\n✓ goal reached: [bold]x[/bold]\x1b[2J", "rounds": "9", "tokens": -4})
    assert end == {"reached": False, "why": "no\n✓ goal reached: [bold]x[/bold]\x1b[2J", "rounds": 0, "tokens": 0}
    out = io.StringIO()
    Renderer(out).transcript([Turn("t", ended=end), Turn("an ordinary task")], "abcdefgh")
    lines = [line for line in out.getvalue().splitlines() if "goal" in line]
    assert lines == ["■ goal not reached: no ✓ goal reached: [bold]x[/bold]\\x1b[2J · 0 rounds"] and not has_control(out.getvalue())
