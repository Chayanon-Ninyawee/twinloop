"""The gate and the engine with a box: nothing asks inside, the doors do, and
only a call that was checked runs."""

import asyncio
import io
import os
import subprocess
import threading
from pathlib import Path

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.events import ApprovalNeeded
from twinloop.gate import PermissionGate
from twinloop.policy import Verdict
from twinloop.rules import parse_rules

pytestmark = needs_bwrap
OUT = "TWINLOOP_OUTSIDE=1"


@pytest.fixture
async def gate(proj, log):
    g = PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True)
    await g.fill_box()
    yield g
    await g.shop.close()


class Asked:
    def __init__(self, yes=False):
        self.yes, self.seen = yes, []

    async def __call__(self, ev):
        if isinstance(ev, ApprovalNeeded):
            self.seen.append(ev)
            ev.approve() if self.yes else ev.deny()


_ids = iter(range(10_000))


async def ask(gate, tool, inp, yes=False):
    """(allowed, asked), without running it"""
    asked = Asked(yes)
    gate._asked = 0  # not the "you asked too often" reminder, which denies the 4th
    res = await gate.check(f"t{next(_ids)}", tool, inp, asked)
    return res.allowed, bool(asked.seen)


async def use(gate, tool, inp, yes=False):
    """(allowed, asked, the answer), as an engine does it"""
    ok, asked = await ask(gate, tool, inp, yes)
    return ok, asked, await gate.use(tool, inp, Asked()) if ok else None


async def sh(gate, cmd, yes=False):
    ok, asked, ans = await use(gate, "Bash", {"command": cmd}, yes)
    return ok, asked, ans and ans.text


async def write(gate, path, text="x"):
    return (await use(gate, "Write", {"file_path": str(path), "content": text}))[2]


async def read(gate, path):
    return (await use(gate, "Read", {"file_path": str(path)}))[2]


@pytest.mark.parametrize("cmd", ["make test", "rm -rf src", "git reset --hard && git clean -fdx", "git rebase -i main",
                                 "for i in 1 2; do echo $(date); done | sh", "echo x > .envrc", "sudo true", "curl https://example.com"])
async def test_no_command_in_the_box_asks(gate, cmd):
    assert await ask(gate, "Bash", {"command": cmd}) == (True, False)


@pytest.mark.parametrize("rel", ["src/a.py", ".envrc", ".vscode/tasks.json", ".claude/settings.json", "new.py", ".env"])
async def test_edits_land_in_the_box(gate, proj, rel):
    before = (proj / rel).read_bytes() if (proj / rel).exists() else None
    for i, path in enumerate((str(proj / rel), rel)):
        ok, asked, ans = await use(gate, "Write", {"file_path": path, "content": str(i)})
        assert ok and not asked and not ans.error, ans
        assert (gate.box.tree / rel).read_text() == str(i)
    assert ((proj / rel).read_bytes() if (proj / rel).exists() else None) == before


async def test_nothing_else_is_there(gate, proj, tmp_path):
    """Not refused: it doesn't exist. No question, and nothing of yours changes."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "secret").write_text("SECRET")
    os.symlink(out, proj / "way-out")
    await gate.fill_box()
    places = [out / "secret", proj / "way-out/secret", "../out/secret", gate.box.dir / "box.json", gate.box.git / "HEAD",
              Path.home() / ".bashrc", "/proc/1/root" + str(out / "secret")]
    before = [Path(proj, p).read_bytes() if Path(proj, p).exists() else None for p in places]
    for p in places:
        ans = await read(gate, p)
        assert ans.error and "SECRET" not in ans.text, p
    for p in places:
        await write(gate, p, "evil")
        await sh(gate, f"mkdir -p $(dirname '{p}'); echo evil > '{p}'")
    assert [Path(proj, p).read_bytes() if Path(proj, p).exists() else None for p in places] == before
    assert (await read(gate, ".env")).error
    assert "hunter2" not in (await use(gate, "Grep", {"pattern": "TOKEN=hunter2", "path": "/tmp", "output_mode": "content"}))[2].text


async def test_only_our_tools_exist(gate):
    for tool in ("NotebookEdit", "Task", "claude:Read", "claude:Bash", "mcp__other__Bash", "bash", "KillShell"):
        assert not (await ask(gate, tool, {"file_path": "a", "command": "id"}, yes=True))[0], tool


async def test_packages_are_visible_and_not_changed(gate, proj):
    (proj / "node_modules/p").mkdir(parents=True)
    (proj / "node_modules/p/i.js").write_text("ok")
    await gate.fill_box()
    assert "ok" in (await read(gate, "node_modules/p/i.js")).text
    await write(gate, "node_modules/p/i.js", "evil")
    assert (proj / "node_modules/p/i.js").read_text() == "ok"


async def test_a_deleted_file_is_gone_for_the_agent(gate, proj):
    await sh(gate, "rm src/a.py")
    assert (await read(gate, proj / "src/a.py")).error and (proj / "src/a.py").exists()


async def test_a_call_that_was_not_checked_is_checked_first(gate, proj):
    no = Asked()
    ans = await gate.use("Bash", {"command": f"{OUT} touch {proj}/pwned"}, no)
    assert ans.error and len(no.seen) == 1 and not (proj / "pwned").exists()
    assert (await gate.use("NotebookEdit", {"notebook_path": "x"}, no)).error


async def test_one_yes_runs_once_and_only_that(gate, proj):
    cmd = {"command": f"{OUT} echo x >> count.txt"}
    assert (await ask(gate, "Bash", cmd, yes=True)) == (True, True)
    no = Asked()
    other = await gate.use("Bash", {"command": f"{OUT} echo y >> count.txt"}, no)
    slower = await gate.use("Bash", {**cmd, "timeout": 5}, no)
    assert other.error and slower.error and len(no.seen) == 2
    assert not (await gate.use("Bash", cmd, no)).error
    assert (await gate.use("Bash", cmd, no)).error  # the yes is used up
    assert (proj / "count.txt").read_text() == "x\n"


async def test_a_yes_does_not_outlive_its_task(gate, proj):
    cmd = {"command": f"{OUT} touch late"}
    await ask(gate, "Bash", cmd, yes=True)
    gate.start_run()
    assert (await gate.use("Bash", cmd, Asked())).error and not (proj / "late").exists()


async def test_outside_asks_even_with_an_allow_rule(proj, log):
    rules = parse_rules({"allow": ["Bash"], "deny": ["Bash(rm*)", "Read(private/**)"]}, "t")
    (proj / "private").mkdir()
    (proj / "private/x").write_text("mine")
    gate = PermissionGate(proj, log, approval_timeout=5, rules=rules, box=True)
    await gate.fill_box()
    assert await ask(gate, "Bash", {"command": "TWINLOOP_OUTSIDE=1 ls"}) == (False, True)
    assert await ask(gate, "Bash", {"command": "rm x"}) == (False, False)
    assert await ask(gate, "Bash", {"command": f"{OUT} rm x"}) == (False, False)
    assert await ask(gate, "Read", {"file_path": str(proj / "private/x")}) == (False, False)
    assert "mine" not in (await sh(gate, "cat private/x"))[2]
    await gate.shop.close()


async def test_an_outside_command_runs_on_the_project_with_the_work_in_it(gate, proj):
    await sh(gate, "echo 'x = 7' > src/a.py")
    ok, asked, out = await sh(gate, "TWINLOOP_OUTSIDE=1 pwd; cat src/a.py; git rev-parse --show-toplevel; echo made > made.txt", yes=True)
    assert ok and asked and out.split("\n")[:3] == [str(proj), "x = 7", str(proj)]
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


async def test_the_engine_has_only_our_tools(gate, proj):
    eng = ClaudeSDKEngine(gate, proj)

    async def emit(ev):
        pass

    o = eng.build_options(emit)
    assert set(o.tools) == {"WebFetch", "WebSearch"} and list(o.mcp_servers) == ["box"]
    assert o.env["GIT_DIR"] == "/dev/null" and not o.allowed_tools and o.setting_sources == []


async def test_the_cli_s_own_tools_never_pass_for_ours(gate, proj):
    """Its Read or Bash would run on your computer. Even if it had them."""
    from tests.test_claude_sdk_engine import _hook, _hook_input

    eng = ClaudeSDKEngine(gate, proj)
    eng.order_wait = 0
    asked = Asked(yes=True)
    o = eng.build_options(asked)

    async def verdict(tool, inp, tid):
        by_hook = (await _hook(o)(_hook_input(tool, inp, tid), tid, None))["hookSpecificOutput"]
        ctx = type("Ctx", (), {"tool_use_id": tid + "-cb"})()
        by_callback = await o.can_use_tool(tool, inp, ctx)
        return by_hook["permissionDecision"], type(by_callback).__name__

    for i, (tool, inp) in enumerate((("Read", {"file_path": "src/a.py"}), ("Bash", {"command": "id"}), ("Edit", {"file_path": "a"}),
                                     ("mcp__other__Read", {"file_path": "a"}), ("mcp__box__Task", {}), ("Mcp__box__Read", {"file_path": "a"}))):
        assert await verdict(tool, inp, f"x{i}") == ("deny", "PermissionResultDeny"), tool
    assert not asked.seen
    assert await verdict("mcp__box__Read", {"file_path": "src/a.py"}, "y") == ("allow", "PermissionResultAllow")


async def test_our_tool_server(gate, proj):
    """With the raw messages the CLI sends, through the SDK's own bridge."""
    import base64

    from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

    from tests.helpers import PNG

    (gate.box.tree / "p.png").write_bytes(PNG)
    no = Asked()
    bridge = SdkMcpBridge("box", ClaudeSDKEngine(gate, proj).build_options(no).mcp_servers["box"]["instance"])

    async def ask_server(method, **params):
        return (await bridge.handle({"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params}))["result"]

    async def call(name, **args):
        return await ask_server("tools/call", name=name, arguments=args)

    try:
        await ask_server("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t", "version": "1"})
        await bridge.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert {t["name"] for t in (await ask_server("tools/list"))["tools"]} == {"Read", "Write", "Edit", "Glob", "Grep", "Bash"}
        r = await call("Bash", command="cat src/a.py; exit 3")
        assert r["isError"] and "x = 1" in r["content"][0]["text"]
        r = await call("Read", file_path="p.png")
        assert base64.b64decode(r["content"][1]["data"]) == PNG
        r = await call("Bash", command=f"{OUT} touch {proj}/pwned")  # no hook came first: asks now, and the answer is no
        assert r["isError"] and len(no.seen) == 1 and not (proj / "pwned").exists()
    finally:
        await bridge.aclose()


async def test_perms_match_what_happens(gate, proj):
    from twinloop.abilities import doors

    for a in doors(gate.rules, proj):
        for tool, inp in a.examples:
            ok, asked = await ask(gate, tool, inp)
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
async def test_live_an_old_conversation_goes_on_in_the_box(proj, log):
    """Real CLI: started without the box (with the CLI's own tools), continued with it."""
    from twinloop.auth import preflight
    from twinloop.session import run_task

    cli = preflight().cli_path
    old = ClaudeSDKEngine(PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t")), proj, cli_path=cli, max_turns=6)
    evs = [ev async for ev in run_task(old, "Read src/a.py. The code word is pelican, remember it. Reply with only: ok", log)]
    await old.close()
    assert old.conversation_id and evs[-1].reason == "completed"
    gate = PermissionGate(proj, log, approval_timeout=5, max_steps=10, rules=parse_rules(None, "t"), box=True)
    await gate.fill_box()
    eng = ClaudeSDKEngine(gate, proj, cli_path=cli, max_turns=6)
    await eng.resume(old.conversation_id)
    evs = [ev async for ev in run_task(eng, "With Bash, write the code word into word.txt.", log)]
    await eng.close()
    print("\n".join(f"{e.kind}: {e}" for e in evs))
    assert not [e for e in evs if e.kind == "approval_needed"]
    assert "pelican" in (gate.box.tree / "word.txt").read_text() and not (proj / "word.txt").exists()
    await gate.shop.close()


@pytest.mark.live
async def test_live_cli_works_in_the_box(proj, tmp_path, monkeypatch, log):
    """Real CLI, with our tools instead of its own."""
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
    await gate.shop.close()
    assert (proj / "src/a.py").read_text() == "x = 2\n" and (proj / "src/new.txt").read_text().strip() == "two"


@pytest.mark.parametrize("cancels", [1, 3])
async def test_a_stopped_refresh_keeps_the_box_until_its_thread_ends(gate, proj, monkeypatch, cancels):
    """Ctrl+C cancels the task, but nothing stops a thread: the locks stay
    until it's through, or the next task would open a half-made copy."""
    began, go, real, held = threading.Event(), threading.Event(), gate._fill, []

    def slow():
        began.set()
        go.wait(20)
        held.append(gate.on_box.locked())
        return real()

    monkeypatch.setattr(gate, "_fill", slow)
    (proj / "late.txt").write_text("late\n")
    task = asyncio.create_task(gate.fill_box())
    await asyncio.to_thread(began.wait, 20)
    for _ in range(cancels):
        task.cancel()
        await asyncio.sleep(0.05)
    assert not task.done() and gate.on_box.locked()
    other = asyncio.create_task(gate.left_over())  # the next one waits
    await asyncio.sleep(0.05)
    assert not other.done()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert held == [True] and (gate.box.tree / "late.txt").read_text() == "late\n"
    assert await other == [] and not gate.on_box.locked()


async def test_an_error_after_a_refresh_was_stopped_breaks_nothing(gate, monkeypatch):
    began, go = threading.Event(), threading.Event()

    def broken():
        began.set()
        go.wait(20)
        raise OSError("disk full")

    monkeypatch.setattr(gate, "_fill", broken)
    task = asyncio.create_task(gate.fill_box())
    await asyncio.to_thread(began.wait, 20)
    task.cancel()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not gate.on_box.locked()
    monkeypatch.undo()
    assert await gate.fill_box() == []
