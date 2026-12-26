""":run <command>: your own commands, in the box and nowhere else."""

import asyncio
import io
import json
import time
from pathlib import Path

import pytest

from tests.test_installs import needs_npm, registry  # noqa: F401
from tests.test_workshop import packages, shop  # noqa: F401
from twinloop import sandbox
from twinloop.engines.fake import FakeEngine
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.rules import Rules
from twinloop.ui import Repl

SECRET = "hunter2-sk-fake"
needs_box = pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")


def make(project, log, box=True, gate=None):
    out = io.StringIO()
    g = gate or PermissionGate(project, log, rules=Rules(), box=box)
    return Repl(FakeEngine(g, []), log, PlainInput(None, out), out, gate=g), g, out


async def run(project, log, command, **kw):
    r, g, out = make(project, log, **kw)
    await asyncio.wait_for(r.command(f":run {command}"), 60)
    return out.getvalue()


@needs_box
async def test_output_and_exit_code(project, log):
    r, g, out = make(project, log)
    await r.command(":run echo hello; echo oops >&2; echo new > made.txt; exit 3")
    text = out.getvalue()
    assert "  hello\n" in text and "  oops\n" in text and "✗ exit 3" in text and "doesn't see" in text
    await r.command(":run cat made.txt src/a.py")  # on the agent's copy, which stays as it is
    assert "  new\n" in out.getvalue() and "✓ exit 0" in out.getvalue()
    assert (g.box.tree / "made.txt").exists() and not (project / "made.txt").exists()
    assert '"type": "user_run"' in log.path.read_text()


@needs_box
async def test_it_runs_on_your_files_as_they_are_now(project, log):
    r, _, out = make(project, log)
    await r.command(":run true")
    (project / "src/a.py").write_text("changed = 1\n")
    await r.command(":run cat src/a.py")
    assert "changed = 1" in out.getvalue()


@needs_box
async def test_it_is_as_contained_as_the_agents_commands(project, log, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text(SECRET)
    (project / ".env").write_text(f"KEY={SECRET}\n")
    out = await run(project, log, f"cat {outside} .env; echo x > {outside}; mkdir -p .git/hooks; echo x > .git/hooks/pre-commit; "
                                  "(exec 3<>/dev/tcp/1.1.1.1/53) && echo ONLINE; echo end")
    assert "end" in out and SECRET not in out and "ONLINE" not in out
    assert outside.read_text() == SECRET and not (project / ".git").exists()


async def test_without_a_box_it_refuses(project, log):
    out = await run(project, log, "touch made.txt", box=False)
    assert "not run" in out and "your own terminal" in out and not (project / "made.txt").exists()


@needs_box
async def test_when_the_box_cannot_run_it_refuses(project, log, monkeypatch):
    r, g, out = make(project, log)
    monkeypatch.setattr(g, "sandbox_available", lambda: False)
    await r.command(":run touch made.txt")
    assert "not run" in out.getvalue() and not (project / "made.txt").exists() and not (g.box.tree / "made.txt").exists()


@pytest.mark.parametrize("box", [False, pytest.param(True, marks=needs_box)])
async def test_what_it_does_not_accept(project, log, box):
    assert "usage" in await run(project, log, "", box=box)
    out = await run(project, log, "TWINLOOP_OUTSIDE=1 touch made.txt", box=box)
    assert "only runs in the box" in out and not (project / "made.txt").exists()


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
    task = asyncio.create_task(r.command(":run yes"))
    async with asyncio.timeout(20):
        while r._run_proc is None or "  y\n" not in out.getvalue():
            await asyncio.sleep(0.01)
        r.on_sigint()
        await task
    assert "✗ stopped" in out.getvalue() and not r.exit_requested


@needs_box
async def test_ctrl_c_stops_it_and_twinloop_stays(project, log):
    r, g, out = make(project, log)
    task = asyncio.create_task(r.command(":run (sleep 3; touch late) & echo started; sleep 60"))
    async with asyncio.timeout(20):
        while "started" not in out.getvalue():
            await asyncio.sleep(0.01)
        began = time.monotonic()
        r.on_sigint()
        r.on_sigint()  # impatient: still no hard exit
        await task
    assert time.monotonic() - began < 10 and not r.exit_requested and r._run_proc is None
    await r.command(":run sleep 3; ls late; echo again")
    assert "  again\n" in out.getvalue() and not (g.box.tree / "late").exists()  # nothing of it goes on


async def test_not_while_a_task_runs(project, log):
    r, _, out = make(project, log, box=False)
    r.running = True
    await r._busy_command(":run touch made.txt")
    assert "not while a task is running" in out.getvalue() and not (project / "made.txt").exists()


def test_the_agent_has_no_way_to_call_it():
    """These skip the approval, so only the UI may use them."""
    import twinloop

    files = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    # Doors are lines in your settings files. Only projectdoors.py opens and closes them: at start after your yes (cli.py),
    # and for what you wrote with `:config` (ui.py). dropping.py asks you about files you dragged into the input box.
    doors = {"tooldoor.add", "tooldoor.take_back", "tooldoor.without", "folderdoor.open_", "folderdoor.close", "commanddoor.allow", "commanddoor.forget",
             "mcpdoor.add", "mcpdoor.remove", "vmdoor.add", "vmdoor.remove", "vmdoor.set_kvm", "projectfile.set_moved"}
    for name in (".user_command", ".user_packages", ".drop_box", "drop.bring_in", "drop.read_picture", "projectdoors.Doors", "projectdoors.move",
                 "projectdoors.edited", "sites.set_here", "configfile.write", "configfile.add", *doors):
        allowed = {"projectdoors.Doors": {"cli.py"}, "projectdoors.move": {"cli.py"}, "projectdoors.edited": {"ui.py"},
                   "sites.set_here": {"projectdoors.py", "gate.py"}, "configfile.write": {"ui.py"}, "configfile.add": {"projectdoors.py", "ui.py"},
                   "drop.bring_in": {"dropping.py"}, "drop.read_picture": {"dropping.py"}}.get(name, {"projectdoors.py"} if name in doors else {"ui.py"})
        assert {n for n, text in files.items() if name + "(" in text or name + "," in text} == allowed, name


@needs_box
@needs_npm
async def test_you_can_install_packages_with_it(shop, packages, log):  # noqa: F811
    r, _, out = make(packages, log, gate=shop)
    await r.command(":run npm install left-demo")
    await r.command(":run node -e \"console.log(require('left-demo'))\"")
    assert "  42\n" in out.getvalue(), out.getvalue()
    assert "left-demo" not in json.loads((packages / "package.json").read_text()).get("dependencies", {})
    await r.command(":run npm install not-there")
    assert "not run" in out.getvalue() and "couldn't be downloaded" in out.getvalue()


@needs_box
async def test_ctrl_c_while_it_gets_packages(project, log, monkeypatch):
    r, g, out = make(project, log)

    async def forever(command):
        await asyncio.sleep(60)

    monkeypatch.setattr(g, "user_packages", forever)
    task = asyncio.create_task(r.command(":run npm install x"))
    async with asyncio.timeout(20):
        while r._run_proc is None:
            await asyncio.sleep(0.01)
        r.on_sigint()
        await task
    assert "stopped while getting" in out.getvalue() and not r.exit_requested and r._run_proc is None
