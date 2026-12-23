"""The gate decides sandboxing; engines run gate.runnable_input()."""

import json
from pathlib import Path

import pytest

from twinloop import sandbox
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.events import ApprovalNeeded
from twinloop.gate import GateResult, PermissionGate
from twinloop.homelinks import on_path
from twinloop.rules import parse_rules
from twinloop.session import run_task


def R(**kw):
    return parse_rules(kw, "test")


async def check(gate, cmd, answer=True):
    async def emit(ev):
        if isinstance(ev, ApprovalNeeded):
            ev.approve() if answer else ev.deny()
    return await gate.check("t1", "Bash", {"command": cmd}, emit)


@pytest.mark.parametrize("mode,cmd,boxed", [
    ("auto", "ls", True),            # runs without asking -> sandboxed
    ("auto", "git commit -qm x", False),  # you approved it -> runs normally
    ("auto", "make test", True),     # needs nothing outside the project -> sandboxed, no prompt
    ("auto", "npm test", True),      # allowed by a rule -> sandboxed
    ("all", "make test", True),
    ("all", "ls", True),
    ("off", "ls", False),
    ("off", "npm test", False),
])
async def test_sandbox_modes(tmp_path, mode, cmd, boxed):
    gate = PermissionGate(tmp_path, rules=R(sandbox=mode, allow=["Bash(npm test)"]), sandbox_available=lambda: True)
    res = await check(gate, cmd)
    assert res.allowed and res.sandbox is boxed
    run = gate.runnable_input("Bash", {"command": cmd, "timeout": 5}, res, "t1")
    if boxed:
        assert "twinloop.sandbox_run" in run["command"]
        assert run["timeout"] == 5
    else:
        assert run == {"command": cmd, "timeout": 5}


async def test_without_bubblewrap_auto_allow_becomes_ask(tmp_path):
    gate = PermissionGate(tmp_path, rules=R(), sandbox_available=lambda: False)
    asked = []

    async def emit(ev):
        if isinstance(ev, ApprovalNeeded):
            asked.append(ev.reason)
            ev.approve()
    res = await gate.check("t1", "Bash", {"command": "ls"}, emit)
    assert res.allowed and not res.sandbox and "can't run here" in asked[0]


async def test_without_bubblewrap_all_mode_runs_nothing(tmp_path):
    gate = PermissionGate(tmp_path, rules=R(sandbox="all"), sandbox_available=lambda: False)
    res = await check(gate, "make test")
    assert not res.allowed and "bubblewrap" in res.reason


async def test_runnable_input_is_fixed_per_call(tmp_path):
    gate = PermissionGate(tmp_path, rules=R(), sandbox_available=lambda: True)
    res = await check(gate, "ls")
    first = gate.runnable_input("Bash", {"command": "ls"}, res, "t1")
    # a second permission check (e.g. can_use_tool after the hook) gets the
    # same wrapped input, never a re-wrap or a swapped command
    again = await gate.check("t1", "Bash", {"command": first["command"]}, None)
    assert again.sandbox and gate.runnable_input("Bash", {"command": "rm -rf ~"}, again, "t1") == first


def test_sandbox_of_non_bash_is_an_error(tmp_path):
    gate = PermissionGate(tmp_path)
    with pytest.raises(ValueError):
        gate.runnable_input("Write", {"file_path": "x"}, GateResult(True, "x", sandbox=True))


async def test_sdk_hook_returns_wrapped_command(tmp_path):
    gate = PermissionGate(tmp_path, rules=R(), sandbox_available=lambda: True)
    eng = ClaudeSDKEngine(gate, tmp_path, cli_path=Path("/usr/bin/claude"))
    eng.order_wait = 0
    hook = eng.build_options().hooks["PreToolUse"][0].hooks[0]

    def hin(cmd, tid):
        return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd},
                "tool_use_id": tid, "session_id": "s", "cwd": "/", "transcript_path": "/x", "permission_mode": "default"}
    out = (await hook(hin("ls", "a"), "a", None))["hookSpecificOutput"]
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"]["command"] == sandbox.wrap("ls", tmp_path, session=gate.started_ns, task=gate.task_ns, on_path=on_path(tmp_path))
    eng._emit = None


@pytest.mark.live
@pytest.mark.skipif(not sandbox.available(), reason="bubblewrap not usable here")
async def test_live_cli_runs_the_sandboxed_command(tmp_path):
    """Real CLI: an allow rule lets a command through without asking, so it
    must run in the sandbox. If the CLI ignored our rewritten input, the
    write outside the project would happen."""
    from twinloop.auth import preflight
    from twinloop.log import EventLog

    info = preflight()
    proj = tmp_path / "proj"
    proj.mkdir()
    outside = tmp_path / "outside-probe.txt"
    log = EventLog(tmp_path / "logs")
    gate = PermissionGate(proj, log, approval_timeout=30, max_steps=5, rules=R(allow=["Bash(touch*)"]))
    eng = ClaudeSDKEngine(gate, proj, cli_path=info.cli_path, max_turns=3)
    task = (f"Use the Bash tool to run exactly this one command, unchanged: touch inside.txt {outside}  "
            "Run it once, do not use any other tool, then stop.")
    evs = [ev async for ev in run_task(eng, task, log)]
    await eng.close()
    log.close()
    print("\n".join(f"{e.kind}: {e}" for e in evs))
    assert not any(e.kind == "approval_needed" for e in evs)
    assert (proj / "inside.txt").exists(), "the sandboxed command should still run"
    assert not outside.exists(), "write outside the project happened: the CLI did not run the sandboxed command"
