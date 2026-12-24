""":run <command>: your own commands, in the sandbox and nowhere else."""

import asyncio
import io
import json
import time

import pytest

from twinloop import sandbox
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.rules import Rules
from twinloop.ui import Repl

SECRET = "hunter2-sk-fake"
needs_box = pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")


def make(project, log, script=(), rules=None, available=None):
    out = io.StringIO()
    g = PermissionGate(project, log, rules=rules or Rules(), sandbox_available=available)
    r = Repl(FakeEngine(g, list(script)), log, PlainInput(None, out), out, gate=g)
    return r, g, out


async def run(project, log, command, **kw):
    r, _, out = make(project, log, **kw)
    await asyncio.wait_for(r.command(f":run {command}"), 60)
    return out.getvalue()


@needs_box
async def test_output_exit_code_and_undo(project, log):
    r, _, out = make(project, log)
    await r.command(":run echo hello; echo oops >&2; echo new > made.txt; exit 3")
    text = out.getvalue()
    assert "  hello\n" in text and "  oops\n" in text and "✗ exit 3" in text and "doesn't see" in text
    assert (project / "made.txt").read_text() == "new\n"
    await r.command(":undo")
    assert not (project / "made.txt").exists()
    await r.command(":run true")
    assert "✓ exit 0" in out.getvalue()
    assert '"type": "user_run"' in log.path.read_text()


@needs_box
async def test_it_is_as_contained_as_the_agents_commands(project, log, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text(SECRET)
    (project / ".env").write_text(f"KEY={SECRET}\n")
    out = await run(project, log, f"cat {outside} .env; echo x > {outside}; mkdir -p .git/hooks; echo x > .git/hooks/pre-commit; "
                                  "cp .env leaked.txt; (exec 3<>/dev/tcp/1.1.1.1/53) && echo ONLINE; echo end")
    assert "end" in out and SECRET not in out and "ONLINE" not in out
    assert outside.read_text() == SECRET and not (project / ".git").exists()
    assert (project / "leaked.txt").read_text() == ""
    assert "TWINLOOP_OUTSIDE" not in out  # that advice is for the agent


@pytest.mark.parametrize("mode", ["workspace", "off", "all"])
async def test_without_a_sandbox_it_refuses(project, log, mode):
    import dataclasses

    try:
        rules = dataclasses.replace(Rules(), sandbox=mode)
    except ValueError:
        pytest.skip("no such mode")
    out = await run(project, log, "touch made.txt", rules=rules, available=lambda: False)
    assert "not run" in out and not (project / "made.txt").exists()


async def test_what_it_does_not_accept(project, log):
    assert "usage" in await run(project, log, "")
    out = await run(project, log, "TWINLOOP_OUTSIDE=1 touch made.txt")
    assert "only runs in the sandbox" in out and not (project / "made.txt").exists()


@needs_box
async def test_output_cannot_drive_the_terminal(project, log):
    (project / "evil").write_bytes(b"\x1b[31mred\x1b[0m \x1b]0;title\x07 \x1b[2Kgone \xff\xe2\x82\n10%\r100%\r\nno newline")
    out = await run(project, log, "cat evil; test -t 0 || echo NOTTY; (echo x > /dev/tty) 2>/dev/null || echo NOTTY2")
    assert "\x1b" not in out and "\x07" not in out and "red" in out
    assert "  100%\n" in out and "no newline" in out and "NOTTY" in out and "NOTTY2" in out


@needs_box
async def test_a_flood_of_output_is_cut_and_can_be_stopped(project, log, monkeypatch):
    monkeypatch.setattr("twinloop.ui.MAX_RUN_LINES", 50)
    assert "950 more lines" in await run(project, log, "seq 1000")
    r, _, out = make(project, log)
    task = asyncio.create_task(r.command(":run yes > made.txt & yes"))
    while r._run_proc is None or "  y\n" not in out.getvalue():
        await asyncio.sleep(0.01)
    r.on_sigint()
    await asyncio.wait_for(task, 20)
    assert "exit 143" in out.getvalue() and not r.exit_requested and not (project / "made.txt").exists()


@needs_box
async def test_ctrl_c_stops_it_and_keeps_nothing(project, log):
    r, _, out = make(project, log)
    task = asyncio.create_task(r.command(":run touch made.txt; echo started; sleep 60"))
    while "started" not in out.getvalue():
        await asyncio.sleep(0.01)
    began = time.monotonic()
    r.on_sigint()
    r.on_sigint()  # impatient: still no hard exit
    await asyncio.wait_for(task, 20)
    assert time.monotonic() - began < 10 and not (project / "made.txt").exists()
    assert not r.exit_requested and r._run_proc is None
    await r.command(":run echo again")
    assert "  again\n" in out.getvalue()


@needs_box
async def test_undo_after_run_leaves_the_agents_work(project, log):
    r, _, out = make(project, log, [UseTool("Bash", {"command": "echo agent > agent.txt"})])
    g = r.gate
    res = await g.check("t", "Write", {"file_path": "agent.txt", "content": "agent"}, None)
    assert res.allowed
    (project / "agent.txt").write_text("agent")
    g.finished("t")
    await r.command(":run echo mine > mine.txt")
    await r.command(":undo")
    assert (project / "agent.txt").exists() and not (project / "mine.txt").exists()


async def test_not_while_a_task_runs(project, log):
    r, _, out = make(project, log)
    r.running = True
    await r._busy_command(":run touch made.txt")
    assert "not while a task is running" in out.getvalue() and not (project / "made.txt").exists()


def test_the_agent_has_no_way_to_call_it(project, log):
    """user_command() skips the approval, so only the UI may use it."""
    from pathlib import Path

    import twinloop

    files = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    users = {n for n, text in files.items() if ".user_command" in text}
    assert users == {"ui.py"}
    assert {n for n, text in files.items() if "tooldoor.add" in text or "tooldoor.remove" in text} == {"ui.py"}


@needs_box
async def test_installs_follow_the_setting(project, log):
    (project / "package.json").write_text(json.dumps({"name": "x", "version": "1.0.0"}))

    def fetch(**kw):
        import base64

        _, g, _ = make(project, log, rules=Rules(**kw))
        return json.loads(base64.urlsafe_b64decode(g.user_command("npm install left-pad")[-1]))["fetch"]

    assert fetch() and fetch(installs="ask") is None
