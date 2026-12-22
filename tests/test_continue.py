import json
import subprocess
import sys

from twinloop.engines.fake import FakeEngine, Say, UseTool
from twinloop.events import ApprovalNeeded, Done, Text, ToolRequest, event_from_dict, event_to_dict
from twinloop.gate import PermissionGate
from twinloop.log import EventLog
from twinloop.session import run_task
from twinloop.transcript import find_last_conversation, load_turns


def test_event_roundtrip():
    for ev in [Text("hi"), ToolRequest("t", "Bash", {"command": "ls"}), Done("completed", "x", model="m")]:
        assert event_from_dict(json.loads(json.dumps(event_to_dict(ev)))) == ev
    back = event_from_dict(event_to_dict(ApprovalNeeded("t", "Bash", {}, "r")))
    assert isinstance(back, ApprovalNeeded) and back._future is None
    assert event_from_dict({"kind": "nope"}) is None
    assert event_from_dict({"kind": "text"}) is None  # missing field


async def _session(project, logdir, tasks, answers, resume=None):
    log = EventLog(logdir)
    log.write("start", {"project": str(project.resolve()), "engine": "fake"})
    eng = FakeEngine(PermissionGate(project, log), [Say("reply"), UseTool("Bash", {"command": "ls"})])
    if resume:
        await eng.resume(resume)
    for task, ok in zip(tasks, answers):
        async for ev in run_task(eng, task, log):
            if isinstance(ev, ApprovalNeeded):
                ev.approve() if ok else ev.deny()
    log.close()
    return eng.conversation_id


async def test_conversation_spans_runs_and_is_found(project, tmp_path):
    logs = tmp_path / "logs"
    cid = await _session(project, logs, ["one", "two"], [True, False])
    other = tmp_path / "other"
    other.mkdir()
    await _session(other, logs, ["elsewhere"], [True])  # other project, newer
    assert find_last_conversation(logs, project, "fake") == cid
    cid2 = await _session(project, logs, ["three"], [True], resume=cid)
    assert cid2 == cid
    turns = load_turns(logs, cid)
    assert [t.task for t in turns] == ["one", "two", "three"]
    assert list(turns[1].approvals.values()) == [False]
    assert any(isinstance(e, Text) and e.text == "reply" for e in turns[0].events)
    assert find_last_conversation(logs, tmp_path / "nowhere", "fake") is None


async def test_truncated_log_line_is_skipped(project, tmp_path):
    logs = tmp_path / "logs"
    cid = await _session(project, logs, ["one"], [True])
    f = next(logs.glob("*.jsonl"))
    f.write_text(f.read_text() + '{"type": "event", "kind": "te')
    assert len(load_turns(logs, cid)) == 1


def _cli(tmp_path, args, stdin):
    proj = tmp_path / "p"
    proj.mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TWINLOOP_LOG_DIR": str(tmp_path / "logs"),
           "TWINLOOP_CONFIG": str(tmp_path / "none.toml")}
    return subprocess.run([sys.executable, "-m", "twinloop.cli", "-C", str(proj), "--engine", "fake", *args],
                          input=stdin, env=env, capture_output=True, text=True, timeout=30)


def test_cli_continue_shows_previous_conversation(tmp_path):
    r1 = _cli(tmp_path, [], "remember the otter\ny\n")
    assert r1.returncode == 0, r1.stderr
    r2 = _cli(tmp_path, ["-c"], "/history\n")
    assert r2.returncode == 0, r2.stderr
    out = r2.stdout
    banner, rest = out.index("twinloop · engine"), out.index("continuing conversation")
    assert banner < rest  # banner first, then transcript
    transcript = out[rest:out.index("now")]
    assert "❯ remember the otter" in transcript
    assert "(fake engine) reading README" in transcript and "echo hello" in transcript
    assert "this conversation: 1 task" in out  # /history sees resumed turns


def test_cli_continue_with_nothing_starts_fresh(tmp_path):
    r = _cli(tmp_path, ["-c"], "")
    assert r.returncode == 0 and "nothing to continue" in r.stdout
