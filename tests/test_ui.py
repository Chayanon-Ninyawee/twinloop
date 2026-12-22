import asyncio
import io
import subprocess
import sys

from twinloop.engines.fake import FakeEngine, Say, UseTool, Wait
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.ui import Repl


def scripted(lines):
    it = iter(lines)

    async def readline():
        await asyncio.sleep(0)
        try:
            return next(it) + "\n"
        except StopIteration:
            return None

    return readline


async def test_repl_approve_then_deny_then_eof(project, log):
    eng = FakeEngine(PermissionGate(project, log), [UseTool("Bash", {"command": "a"}), UseTool("Bash", {"command": "b"})])
    out = io.StringIO()
    await Repl(eng, log, PlainInput(scripted(["fix it", "y", "n"])), out).loop()
    assert [s.input["command"] for s in eng.executed] == ["a"]
    text = out.getvalue()
    assert "needs approval" in text and "✓ completed" in text and "bye" in text


async def test_eof_at_approval_denies(project, log):
    eng = FakeEngine(PermissionGate(project, log), [UseTool("Edit", {"file_path": "src/a.py", "old_string": "x", "new_string": "y"})])
    out = io.StringIO()
    await Repl(eng, log, PlainInput(scripted(["go"])), out).loop()
    assert eng.executed == []
    assert "denied (no answer)" in out.getvalue()


async def test_ctrl_c_during_approval_cancels_run_and_returns_to_prompt(project, log):
    eng = FakeEngine(PermissionGate(project, log), [UseTool("Bash", {"command": "x"}), Say("after")])
    never = asyncio.Event()

    async def readline():
        await never.wait()

    out = io.StringIO()
    repl = Repl(eng, log, PlainInput(readline), out)
    t = asyncio.create_task(repl.run_one("task"))
    await asyncio.sleep(0.05)
    repl.on_sigint()
    done = await asyncio.wait_for(t, 2)
    assert done.reason == "cancelled" and eng.executed == []
    assert not repl.exit_requested and not repl.running


async def test_ctrl_c_during_work_cancels(project, log):
    eng = FakeEngine(PermissionGate(project, log), [Wait(10), Say("never")])
    repl = Repl(eng, log, PlainInput(scripted([])), io.StringIO())
    t = asyncio.create_task(repl.run_one("task"))
    await asyncio.sleep(0.05)
    repl.on_sigint()
    assert (await asyncio.wait_for(t, 2)).reason == "cancelled"


async def test_ctrl_c_at_prompt_exits(project, log):
    never = asyncio.Event()

    async def readline():
        await never.wait()

    repl = Repl(FakeEngine(PermissionGate(project, log), []), log, PlainInput(readline), io.StringIO())
    t = asyncio.create_task(repl.loop())
    await asyncio.sleep(0.05)
    repl.on_sigint()
    await asyncio.wait_for(t, 2)
    assert repl.exit_requested


def test_cli_refuses_api_key(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "ANTHROPIC_API_KEY": "sk-test-DONOTPRINT"}
    r = subprocess.run([sys.executable, "-m", "twinloop.cli", "-C", str(tmp_path), "hi"],
                       env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 2
    assert "ANTHROPIC_API_KEY is set" in r.stderr and "DONOTPRINT" not in r.stderr + r.stdout


def test_cli_fake_engine_end_to_end(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TWINLOOP_LOG_DIR": str(tmp_path / "logs")}
    r = subprocess.run([sys.executable, "-m", "twinloop.cli", "-C", str(proj), "--engine", "fake"],
                       input="do a thing\ny\n", env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "needs approval" in r.stdout and "✓ completed" in r.stdout
    logs = list((tmp_path / "logs").glob("*.jsonl"))
    assert len(logs) == 1 and '"kind": "approval_needed"' in logs[0].read_text()


def test_real_sigint_cancels_run_then_exits(tmp_path):
    import signal
    import time

    proj = tmp_path / "p"
    proj.mkdir()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TWINLOOP_LOG_DIR": str(tmp_path / "logs")}
    p = subprocess.Popen([sys.executable, "-m", "twinloop.cli", "-C", str(proj), "--engine", "fake"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    p.stdin.write("go\n")
    p.stdin.flush()
    time.sleep(1.0)  # fake engine is now waiting at the Bash approval
    p.send_signal(signal.SIGINT)
    time.sleep(0.5)
    p.send_signal(signal.SIGINT)  # now at the prompt: exits
    out, err = p.communicate(timeout=10)
    assert p.returncode == 0, err
    assert "cancelling" in out and "■ cancelled" in out and "bye" in out
    assert "Traceback" not in err


def _run_fake(tmp_path, stdin):
    proj = tmp_path / "p"
    proj.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TWINLOOP_LOG_DIR": str(tmp_path / "logs"),
           "TWINLOOP_CONFIG": str(tmp_path / "none.toml")}
    return subprocess.run([sys.executable, "-m", "twinloop.cli", "-C", str(proj), "--engine", "fake", "task"],
                          stdin=stdin, env=env, capture_output=True, text=True, timeout=20)


def test_stdin_devnull_denies_immediately(tmp_path):
    with open("/dev/null") as f:
        r = _run_fake(tmp_path, f)
    assert "Traceback" not in r.stderr, r.stderr
    assert "denied (no answer)" in r.stdout


def test_stdin_regular_file_answers(tmp_path):
    ans = tmp_path / "answers.txt"
    ans.write_text("y\n")
    with open(ans) as f:
        r = _run_fake(tmp_path, f)
    assert "Traceback" not in r.stderr, r.stderr
    assert "hello" in r.stdout and r.returncode == 0


def test_remember_adds_to_prompt_history(tmp_path):
    from prompt_toolkit.history import FileHistory

    from twinloop.inputs import remember

    f = tmp_path / "h"
    remember("fix it", f)
    remember("again", f)
    assert list(FileHistory(str(f)).load_history_strings()) == ["again", "fix it"]
