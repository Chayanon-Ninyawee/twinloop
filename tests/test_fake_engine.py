import asyncio
import json

from twinloop.engines.base import Engine
from twinloop.engines.fake import Crash, FakeEngine, Say, UseTool, Wait
from twinloop.events import ApprovalNeeded, Done, Error, Text, ToolResult
from twinloop.gate import PermissionGate
from twinloop.session import run_task


async def collect(engine, log, answer=True, task="t"):
    out = []
    async for ev in run_task(engine, task, log):
        out.append(ev)
        if isinstance(ev, ApprovalNeeded):
            ev.approve() if answer else ev.deny()
    return out


def kinds(evs):
    return [e.kind for e in evs if e.kind not in ("usage", "text_delta")]


async def test_fake_engine_satisfies_protocol(project, log):
    assert isinstance(FakeEngine(PermissionGate(project), []), Engine)


async def test_read_and_ordinary_edit_run_without_approval_and_code_file_asks(project, log):
    eng = FakeEngine(PermissionGate(project, log), [
        Say("looking"),
        UseTool("Read", {"file_path": "src/a.py"}),
        UseTool("Edit", {"file_path": "src/a.py"}),
        UseTool("Edit", {"file_path": ".husky/pre-commit"}),
    ])
    evs = await collect(eng, log, answer=True)
    assert kinds(evs) == ["text", "tool_request", "tool_result", "tool_request", "tool_result",
                          "tool_request", "approval_needed", "tool_result", "done"]
    assert [s.name for s in eng.executed] == ["Read", "Edit", "Edit"]


async def test_denied_tool_does_not_execute(project, log):
    eng = FakeEngine(PermissionGate(project, log), [UseTool("Bash", {"command": "rm -rf /"})])
    evs = await collect(eng, log, answer=False)
    assert eng.executed == []
    res = [e for e in evs if isinstance(e, ToolResult)][0]
    assert res.is_error and "denied" in res.output
    assert evs[-1].reason == "completed"


async def test_step_limit_ends_run(project, log):
    script = [UseTool("Read", {"file_path": "src/a.py"})] * 3
    eng = FakeEngine(PermissionGate(project, log, max_steps=1), script)
    evs = await collect(eng, log, answer=False)
    assert evs[-1].reason == "step_limit" and len(eng.executed) == 1
    eng = FakeEngine(PermissionGate(project, log, max_steps=1), script)
    evs = await collect(eng, log, answer=True)  # "keep going?" yes
    assert evs[-1].reason == "completed" and len(eng.executed) == 3


async def test_crash_becomes_error_then_done(project, log):
    evs = await collect(FakeEngine(PermissionGate(project, log), [Say("x"), Crash("kaboom")]), log)
    assert isinstance(evs[-2], Error) and "kaboom" in evs[-2].message
    assert evs[-1].reason == "error"


async def test_cancel_during_wait(project, log):
    eng = FakeEngine(PermissionGate(project, log), [Say("a"), Wait(10), Say("never")])
    out = []

    async def consume():
        async for ev in run_task(eng, "t", log):
            out.append(ev)

    t = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    await eng.cancel()
    await asyncio.wait_for(t, 2)
    assert out[-1] == Done("cancelled")
    assert Text("never") not in out


async def test_cancel_during_approval_denies_and_stops(project, log):
    eng = FakeEngine(PermissionGate(project, log), [UseTool("Bash", {"command": "git commit -qm x"}), Say("after")])
    out = []

    async def consume():
        async for ev in run_task(eng, "t", log):
            out.append(ev)
            if isinstance(ev, ApprovalNeeded):
                await eng.cancel()  # user hit Ctrl+C at the prompt

    await asyncio.wait_for(consume(), 2)
    assert eng.executed == []
    assert out[-1] == Done("cancelled")


async def test_every_event_is_logged(project, log):
    eng = FakeEngine(PermissionGate(project, log), [Say("hi"), UseTool("Bash", {"command": "git commit -qm x"})])
    evs = await collect(eng, log)
    recs = [json.loads(l) for l in log.path.read_text().splitlines()]
    logged = [r["kind"] for r in recs if r["type"] == "event"]
    assert logged == [e.kind for e in evs if e.kind != "text_delta"]  # usage too; deltas are not logged
    assert recs[0]["type"] == "task"
