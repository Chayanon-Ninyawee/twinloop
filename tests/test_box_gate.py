"""The gate and the engine with a box: nothing asks inside, the doors do, and
what runs is exactly what was checked."""

import io
import os
import subprocess

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_claude_sdk_engine import _hook, _hook_input
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.events import ApprovalNeeded
from twinloop.gate import PermissionGate
from twinloop.policy import Verdict
from twinloop.rules import parse_rules

pytestmark = needs_bwrap


@pytest.fixture
async def gate(proj, log):
    g = PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True)
    await g.fill_box()
    return g


class Asked:
    def __init__(self, yes=False):
        self.yes, self.seen = yes, []

    async def __call__(self, ev):
        if isinstance(ev, ApprovalNeeded):
            self.seen.append(ev)
            ev.approve() if self.yes else ev.deny()


_ids = iter(range(10_000))


async def use(gate, tool, inp, yes=False):
    """(allowed, asked, what would run)"""
    asked, tid = Asked(yes), f"t{next(_ids)}"
    gate._asked = 0  # not the "you asked too often" reminder, which denies the 4th
    res = await gate.check(tid, tool, inp, asked)
    return res.allowed, bool(asked.seen), gate.runnable_input(tool, inp, res, tid) if res.allowed else None


async def sh(gate, cmd, yes=False):
    ok, asked, run = await use(gate, "Bash", {"command": cmd}, yes)
    out = subprocess.run(run["command"], shell=True, executable="/bin/bash", capture_output=True, text=True,
                         cwd=gate.work_root, env={**os.environ, "GIT_DIR": "/dev/null"}) if ok else None
    return ok, asked, out and out.stdout + out.stderr


@pytest.mark.parametrize("cmd", ["make test", "rm -rf src", "git reset --hard && git clean -fdx", "git rebase -i main",
                                 "for i in 1 2; do echo $(date); done | sh", "echo x > .envrc", "sudo true", "curl https://example.com"])
async def test_no_command_in_the_box_asks(gate, cmd):
    ok, asked, run = await use(gate, "Bash", {"command": cmd})
    assert ok and not asked and "sandbox_run" in run["command"]


@pytest.mark.parametrize("rel", ["src/a.py", ".envrc", ".vscode/tasks.json", ".claude/settings.json", "new.py", ".env"])
async def test_edits_land_in_the_box(gate, proj, rel):
    for path in (str(proj / rel), rel, str(gate.box.tree / rel)):
        ok, asked, run = await use(gate, "Write", {"file_path": path, "content": "x"})
        assert ok and not asked and run["file_path"] == str(gate.box.tree / rel)


@pytest.mark.parametrize("path", ["{proj}/.git/config", "{tree}/.git/config", ".git/hooks/pre-commit", "{tree}/../git/config",
                                  "{tree}/../box.json", "{proj}/sub/.git/config", "{proj}/src/../.git/config"])
async def test_edit_tools_never_reach_a_git_folder(gate, proj, path):
    raw = path.format(proj=proj, tree=gate.box.tree)
    ok, _, _ = await use(gate, "Write", {"file_path": raw, "content": "x"})
    assert not ok


async def test_edits_elsewhere_ask(gate, proj, tmp_path):
    os.symlink(tmp_path, proj / "way-out")
    await gate.fill_box()
    for path in (tmp_path / "x", proj / "way-out/x", "/etc/hosts", "~/.bashrc"):
        ok, asked, _ = await use(gate, "Write", {"file_path": str(path), "content": "x"})
        assert asked and not ok, path


async def test_a_decoy_path_does_not_help(gate, proj, tmp_path):
    """One path in the box, one outside: refused, whichever field is which, even with a yes."""
    away = str(tmp_path / "x.ipynb")
    for a, b in (("src/a.py", away), (away, "src/a.py")):
        ok, _, _ = await use(gate, "NotebookEdit", {"file_path": a, "notebook_path": b, "new_source": ""}, yes=True)
        assert not ok


async def test_reads(gate, proj):
    (proj / "node_modules/p").mkdir(parents=True)
    (proj / "node_modules/p/i.js").write_text("ok")
    ok, asked, run = await use(gate, "Read", {"file_path": str(proj / "src/a.py")})
    assert ok and not asked and run["file_path"] == str(gate.box.tree / "src/a.py")
    ok, asked, run = await use(gate, "Read", {"file_path": str(gate.box.tree / "node_modules/p/i.js")})
    assert ok and not asked and run["file_path"] == str(proj / "node_modules/p/i.js")
    for secret in (proj / ".env", ".env", gate.box.tree / ".env", "/etc/passwd"):
        ok, asked, _ = await use(gate, "Read", {"file_path": str(secret)})
        assert asked and not ok, secret


async def test_a_search_stays_in_the_box(gate, proj):
    for inp in ({"pattern": "hunter2"}, {"pattern": "hunter2", "path": str(proj)}, {"pattern": "hunter2", "path": "."}):
        ok, asked, run = await use(gate, "Grep", inp)
        assert ok and not asked and run["path"] == str(gate.box.tree)
    assert not (await use(gate, "Glob", {"pattern": "../../**"}))[0]


async def test_a_deleted_file_is_gone_for_the_agent(gate, proj):
    await sh(gate, "rm src/a.py")
    _, _, run = await use(gate, "Read", {"file_path": str(proj / "src/a.py")})
    assert run["file_path"] == str(gate.box.tree / "src/a.py") and not os.path.exists(run["file_path"])


async def test_a_call_that_was_not_checked_does_not_run(gate):
    ok, _, run = await use(gate, "Write", {"file_path": "a", "content": "x"})
    res = await gate.check("same", "Write", {"file_path": "a", "content": "x"}, Asked())
    assert gate.runnable_input("Write", {"file_path": "/etc/hosts"}, res, "same")["file_path"] == str(gate.box.tree / "a")
    with pytest.raises(ValueError):
        gate.runnable_input("Bash", {"command": "id"}, res, "never-seen")


async def test_outside_asks_even_with_an_allow_rule(proj, log):
    rules = parse_rules({"allow": ["Bash"], "deny": ["Bash(rm*)", "Read(private/**)"]}, "t")
    (proj / "private").mkdir()
    (proj / "private/x").write_text("mine")
    gate = PermissionGate(proj, log, approval_timeout=5, rules=rules, box=True)
    await gate.fill_box()
    assert (await use(gate, "Bash", {"command": "TWINLOOP_OUTSIDE=1 ls"}))[:2] == (False, True)
    assert (await use(gate, "Bash", {"command": "rm x"}))[:2] == (False, False)
    for p in (proj / "private/x", gate.box.tree / "private/x"):
        assert (await use(gate, "Read", {"file_path": str(p)}))[:2] == (False, False)


async def test_an_outside_command_runs_on_the_project_with_the_work_in_it(gate, proj):
    await sh(gate, "echo 'x = 7' > src/a.py")
    ok, asked, out = await sh(gate, "TWINLOOP_OUTSIDE=1 pwd; cat src/a.py; git rev-parse --show-toplevel; echo made > made.txt", yes=True)
    assert ok and asked and out.split("\n")[:3] == [str(proj), "x = 7", str(proj)]
    gate._outside.add("done")
    gate.finished("done")
    assert (gate.box.tree / "made.txt").read_text() == "made\n"


async def test_a_whole_task_without_a_question(gate, proj):
    ok, asked, out = await sh(gate, "git config user.name t; git config user.email t@example.com; echo 'x = 2' > src/a.py && "
                                    "git add -A && git commit -qm two && echo e > .envrc")
    assert ok and not asked and "Error" not in out
    assert (proj / "src/a.py").read_text() == "x = 1\n"
    res, moved, waiting = await gate.empty_box()
    assert res.changed == [] or res.changed == ["src/a.py"]
    assert moved == ["main"] and not waiting and [h.path for h in res.held] == [".envrc"]
    assert (proj / "src/a.py").read_text() == "x = 2\n"
    assert subprocess.run([*GIT, "-C", str(proj), "status", "--porcelain"], capture_output=True, text=True).stdout == ""


async def test_no_box_where_there_is_no_sandbox(proj, log):
    with pytest.raises(ValueError):
        PermissionGate(proj, log, rules=parse_rules(None, "t"), box=True, sandbox_available=lambda: False)


async def test_the_engine_works_in_the_box(gate, proj):
    eng = ClaudeSDKEngine(gate, proj)
    eng.order_wait = 0
    seen = []

    async def emit(ev):
        seen.append(ev)

    o = eng.build_options(emit)
    assert o.cwd == str(gate.box.tree) and o.env["GIT_DIR"] == "/dev/null"
    out = (await _hook(o)(_hook_input("Edit", {"file_path": str(gate.box.tree / "src/a.py"), "old_string": "1", "new_string": "2"}), "tu_1", None))
    out = out["hookSpecificOutput"]
    assert out["permissionDecision"] == "allow"
    assert seen[0].input["file_path"] == str(proj / "src/a.py")  # you see your own paths
    out = (await _hook(o)(_hook_input("Read", {"file_path": str(proj / "src/a.py")}, "tu_2"), "tu_2", None))["hookSpecificOutput"]
    assert out["updatedInput"]["file_path"] == str(gate.box.tree / "src/a.py")


async def test_perms_match_what_happens(gate, proj):
    from twinloop.abilities import box_abilities

    for a in box_abilities(gate.rules, proj):
        for tool, inp in a.examples:
            ok, asked, _ = await use(gate, tool, inp)
            want = gate.preview(tool, inp)[0].verdict
            assert (ok, asked) == {Verdict.ALLOW: (True, False), Verdict.ASK: (False, True), Verdict.DENY: (False, False)}[want], inp


async def test_waiting_shows_the_change_and_takes_one_key(gate, proj, log):
    from tests.test_ui import scripted
    from twinloop.engines.fake import FakeEngine
    from twinloop.inputs import PlainInput
    from twinloop.ui import Repl

    await sh(gate, "echo 'export A=1' > .envrc; echo '{}' > .mcp.json; echo q > my.pem")
    out = io.StringIO()
    ui = Repl(FakeEngine(gate, []), log, PlainInput(scripted(["y", "n", ""])), out, gate=gate)
    await ui.cmd_waiting()
    text = out.getvalue()
    assert "+export A=1" in text
    assert (proj / ".envrc").read_text() == "export A=1\n" and not (proj / ".mcp.json").exists() and not (proj / "my.pem").exists()
    assert not (gate.box.tree / ".mcp.json").exists() and (gate.box.tree / "my.pem").exists()


@pytest.mark.live
async def test_live_cli_works_in_the_box(proj, tmp_path, monkeypatch, log):
    """Real CLI, with your normal project paths: it may look at a path before
    our hook replaces it, and only the box has the new file."""
    from twinloop.auth import preflight
    from twinloop.session import run_task

    info = preflight()
    gate = PermissionGate(proj, log, approval_timeout=5, max_steps=20, rules=parse_rules(None, "t"), box=True)
    await gate.fill_box()
    eng = ClaudeSDKEngine(gate, proj, cli_path=info.cli_path, max_turns=12)
    task = (f"Do these steps in order, with exactly these tools and absolute paths. 1. Read {proj}/src/a.py  2. With Edit, change x = 1 "
            f"to x = 2 in {proj}/src/a.py  3. With Write, create {proj}/src/new.txt holding the word one  4. With Edit, change one to two in "
            f"{proj}/src/new.txt  5. With Bash run: cat src/a.py src/new.txt > seen.txt  6. With Grep search for two in {proj}/src  Then stop.")
    evs = [ev async for ev in run_task(eng, task, log)]
    await eng.close()
    print("\n".join(f"{e.kind}: {e}" for e in evs))
    assert not [e for e in evs if e.kind == "approval_needed" or (e.kind == "tool_result" and e.is_error)]
    assert (proj / "src/a.py").read_text() == "x = 1\n" and not (proj / "src/new.txt").exists()
    assert (gate.box.tree / "seen.txt").read_text().split() == ["x", "=", "2", "two"]
    assert str(gate.box.tree) not in str(evs)
    await gate.empty_box()
    assert (proj / "src/a.py").read_text() == "x = 2\n" and (proj / "src/new.txt").read_text().strip() == "two"
