"""Without a box every edit asks and is backed up by the gate first, so :undo
and :diff cover whole tasks. What you weren't shown is listed before code runs."""

import io
import os
import subprocess

import pytest

from tests.helpers import agent_edit
from twinloop import undo
from twinloop.engines.claude_sdk import ClaudeSDKEngine
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.events import ApprovalNeeded, event_to_dict
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.log import EventLog
from twinloop.rules import parse_rules
from twinloop.ui import Repl

MAKE = {"command": "make install"}


def write(gate, path, text):
    return UseTool("Write", {"file_path": path, "content": text},
                   effect=lambda inp: _put(gate.project_root / inp["file_path"], inp["content"]))


def _put(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def answering(answer, remember=False):
    seen = []

    async def emit(ev):
        if isinstance(ev, ApprovalNeeded):
            seen.append(ev)
            ev.approve(remember=remember) if answer else ev.deny()

    emit.seen = seen
    return emit


async def edit(gate, tid, path, text, emit=None):
    """An edit you said yes to, unless `emit` answers otherwise."""
    emit = emit or answering(True)
    res = await gate.check(tid, "Write", {"file_path": path, "content": text}, emit)
    if res.allowed:
        _put(gate.project_root / path, text)
        gate.finished(tid)
    return res, emit.seen


async def test_undo_reverts_the_whole_task_then_the_one_before(project):
    g = PermissionGate(project)
    a, new = project / "src/a.py", project / "docs/deep/new.md"
    await edit(g, "t1", "src/a.py", "first task\n")
    g.start_run()
    await edit(g, "t2", "src/a.py", "one\n")
    await edit(g, "t3", "docs/deep/new.md", "hi\n")
    await edit(g, "t4", "src/a.py", "two\n")
    res = undo.undo_task(project)
    assert not res.skipped and set(res.restored) >= {"src/a.py", "docs/deep/new.md"}
    assert a.read_text() == "first task\n" and not new.exists() and not (project / "docs").exists()
    assert not undo.undo_task(project).skipped
    assert a.read_text() == "x = 1\n"
    assert undo.undo_task(project).nothing


async def test_undo_keeps_what_you_changed_after_the_task(project):
    g = PermissionGate(project)
    await edit(g, "t1", "src/a.py", "agent\n")
    await edit(g, "t2", "b.txt", "agent\n")
    (project / "src/a.py").write_text("yours\n")
    res = undo.undo_task(project)
    assert res.kept and any("src/a.py (changed since)" in s for s in res.skipped)
    assert (project / "src/a.py").read_text() == "yours\n" and not (project / "b.txt").exists()
    assert undo.undo_task(project).nothing  # tried, nothing left to restore: passed over


async def test_edit_through_a_symlink_restores_the_real_file(project):
    os.symlink("src/a.py", project / "link.txt")
    g = PermissionGate(project)
    await edit(g, "t1", "link.txt", "new\n")
    assert (project / "src/a.py").read_text() == "new\n"
    undo.undo_task(project)
    assert (project / "src/a.py").read_text() == "x = 1\n" and (project / "link.txt").is_symlink()


async def test_an_edit_that_changed_nothing_leaves_no_record(project):
    g = PermissionGate(project)
    assert (await g.check("t1", "Edit", {"file_path": "src/a.py"}, answering(True))).allowed
    assert undo.runs(project)  # written before the tool runs
    g.finished("t1")
    g.finished("t1")  # safe to repeat
    assert not undo.runs(project)


async def test_your_yes_does_not_need_a_backup(project, monkeypatch):
    monkeypatch.setattr(undo, "MAX_BACKUP_BYTES", 0)
    g = PermissionGate(project)
    assert not (await edit(g, "t1", "src/a.py", "y\n", answering(False)))[0].allowed
    assert (await edit(g, "t2", "src/a.py", "y\n"))[0].allowed
    assert (await edit(g, "t3", str(project.parent / "beside.txt"), "y\n"))[0].allowed  # nothing to undo there
    assert undo.undo_task(project).nothing


@pytest.mark.parametrize("bwrap", [True, False])
async def test_every_edit_asks_without_a_box(project, bwrap):
    g = PermissionGate(project, rules=parse_rules({"allow": ["Edit", "Write"]}, "t"), sandbox_available=lambda: bwrap)
    res, asked = await edit(g, "t1", "src/a.py", "y\n", answering(False))
    assert not res.allowed and len(asked) == 1 and (project / "src/a.py").read_text() == "x = 1\n"


async def test_only_edits_you_approved_yourself_count_as_reviewed(project):
    g = PermissionGate(project)
    agent_edit(g, "src/a.py", "y\n")                                           # it came out of the box
    await edit(g, "t2", "src/b.py", "b\n")                                     # you said y
    await edit(g, "t3", "src/c.py", "one\n", answering(True, remember=True))   # allowed for the session
    assert {p for p, _ in undo.changed_since(project, g.started_ns)} == {"src/a.py", "src/c.py"}
    no = answering(False)
    assert (await edit(g, "t4", "src/c.py", "two\n", no))[0].allowed and not no.seen
    undo.undo_task(project)  # approved ones are undoable too
    assert not (project / "src/b.py").exists() and not (project / "src/c.py").exists()


async def test_running_code_after_an_unreviewed_edit_is_flagged(project):
    g = PermissionGate(project)
    agent_edit(g, "src/a.py", "y\n")
    emit = answering(False)
    await g.check("t2", "Bash", MAKE, emit)
    ev = emit.seen[0]
    assert ev.risk == "medium" and ev.changes == [("src/a.py", "+1 -1")]
    assert "+y" in dict(ev._diff)["src/a.py"] and "_diff" not in event_to_dict(ev)
    (project / "src/a.py").write_text("x = 1\n")  # back to how it was: nothing to warn about
    await g.check("t3", "Bash", MAKE, emit)
    assert not emit.seen[1].changes


async def test_changed_files_are_listed_even_without_a_diff(project, monkeypatch):
    def broken(*_a, **_k):
        raise OSError("x")

    monkeypatch.setattr(undo, "session_diff", broken)
    g = PermissionGate(project)
    agent_edit(g, "src/a.py", "y\n")
    emit = answering(False)
    await g.check("t2", "Bash", MAKE, emit)
    assert emit.seen[0].risk == "medium" and emit.seen[0].changes == [("src/a.py", "changed")]


async def test_docs_and_caches_do_not_raise_the_warning(project):
    g = PermissionGate(project)
    agent_edit(g, "NOTES.md", "y\n")
    agent_edit(g, ".pytest_cache/v/lastfailed", "{}\n")
    emit = answering(False)
    await g.check("t3", "Bash", MAKE, emit)
    await g.check("t4", "Bash", {"command": "bash NOTES.md"}, emit)  # unless it's what runs
    agent_edit(g, "requirements.txt", "evil\n")
    await g.check("t6", "Bash", MAKE, emit)
    assert [[p for p, _ in ev.changes] for ev in emit.seen] == [[], ["NOTES.md"], ["requirements.txt"]]


@pytest.mark.parametrize("setup, warns", [
    ([], False),
    ([("hook", "pre-commit")], True),
    ([("config", "core.hooksPath", "scripts")], True),
    ([("config", "filter.x.clean", "./a.sh")], True),
    ([("config", "filter.lfs.clean", "git-lfs clean -- %f")], False),
    ([("config", "core.fsmonitor", "./a.sh")], True),
])
async def test_commit_warns_only_if_it_runs_code(project, monkeypatch, tmp_path, setup, warns):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / "scripts").mkdir()
    (project / "scripts/pre-commit").write_text("x")
    for kind, *args in setup:
        if kind == "hook":
            (project / ".git/hooks").mkdir(exist_ok=True)
            (project / ".git/hooks" / args[0]).write_text("make check")
        else:
            subprocess.run(["git", "-C", str(project), "config", *args], check=True)
    g = PermissionGate(project)
    agent_edit(g, "src/a.py", "y\n")
    emit = answering(False)
    await g.check("t2", "Bash", {"command": "git commit -qm x"}, emit)
    await g.check("t3", "Bash", {"command": "git add src/a.py"}, emit)  # only names the file
    await g.check("t4", "Bash", {"command": "git -C . commit -qm x"}, emit)  # can't tell which repo: warn
    assert [bool(ev.changes) for ev in emit.seen] == [warns, False, True]


async def test_approval_shows_changed_files_and_v_shows_the_diff(project):
    out = io.StringIO()
    g = PermissionGate(project)
    agent_edit(g, "src/a.py", "evil()\n")
    eng = FakeEngine(g, [UseTool("Bash", MAKE)])
    lines = iter(["go", "v", "n"])

    async def read():
        return next(lines, None)

    await Repl(eng, EventLog(project.parent / "logs"), PlainInput(read, out), out).loop()
    text = out.getvalue()
    box = text[text.index("needs approval"):]
    assert "Changed files:" in box and "+1 -1" in box
    assert box.index("Press v") < box.index("+evil()") and "v view changes" in box
    assert "in the box" not in box and "s run" not in box  # there is none


def test_file_names_in_the_approval_box_are_cleaned():
    from twinloop.render import safe_event

    ev = safe_event(ApprovalNeeded("t", "Bash", {}, "r", notes=[("high", "a\x1b[2K")], changes=[("b\x1b[2K.py", "+1 -0")]))
    assert "\x1b" not in ev.notes[0][1] + ev.changes[0][0]


async def test_diff_is_one_per_file_from_before_the_task(project):
    (project / "bin.dat").write_bytes(b"\0\1")
    g = PermissionGate(project)
    await edit(g, "t1", "src/a.py", "x = 2\n")
    await edit(g, "t2", "src/a.py", "x = 3\n")
    await edit(g, "t3", "new.txt", "hi\n")
    await edit(g, "t4", "bin.dat", "text")
    await edit(g, "t5", "gone.txt", "tmp")
    (project / "gone.txt").unlink()
    d = dict(undo.task_diff(project))
    assert set(d) == {"src/a.py", "new.txt", "bin.dat"}
    assert "-x = 1" in d["src/a.py"] and "+x = 3" in d["src/a.py"] and "+x = 2" not in d["src/a.py"]
    assert d["new.txt"][0] == "--- /dev/null" and "binary" in d["bin.dat"][0]
    assert undo.changed_by_task(project, g.task_ns) == ["bin.dat", "new.txt", "src/a.py"]


# -- engines ------------------------------------------------------------------------

async def test_sdk_hooks_complete_the_undo_record(project, log):
    g = PermissionGate(project, log)
    eng = ClaudeSDKEngine(g, project)
    eng.order_wait = 0
    hooks = eng.build_options(answering(True)).hooks
    [pre] = hooks["PreToolUse"]
    assert pre.matcher is None and pre.on_failure == "block"
    for event, tid in (("PostToolUse", "a"), ("PostToolUseFailure", "b")):
        data = {"tool_name": "Write", "tool_input": {"file_path": "src/a.py", "content": tid}, "tool_use_id": tid}
        out = await pre.hooks[0](data, tid, None)
        assert out["hookSpecificOutput"]["permissionDecision"] == "allow" and tid in g._edits
        (project / "src/a.py").write_text(tid)
        [post] = hooks[event]
        assert "Write" in post.matcher and await post.hooks[0](data, tid, None) == {}
        assert tid not in g._edits
    undo.undo_task(project)
    assert (project / "src/a.py").read_text() == "x = 1\n"


async def test_sdk_tool_result_completes_the_record_without_the_hook(project, log):
    from claude_agent_sdk import ToolResultBlock, UserMessage

    g = PermissionGate(project, log)
    eng = ClaudeSDKEngine(g, project)
    await g.check("a", "Write", {"file_path": "src/a.py", "content": "y"}, answering(True))
    assert "a" in g._edits
    await eng._translate(UserMessage(content=[ToolResultBlock("a", "ok", False)]), answering(False))
    assert not g._edits


@pytest.mark.live
async def test_live_edit_without_a_box_asks_and_is_undoable(tmp_path):
    """Real CLI: the after-edit hook really fires, and :undo reverts the edit."""
    from twinloop.auth import preflight
    from twinloop.session import run_task

    info = preflight()
    proj = tmp_path / "proj"
    proj.mkdir()
    log = EventLog(tmp_path / "logs")
    g = PermissionGate(proj, log, approval_timeout=30, max_steps=5)
    calls, asked, finished = [], [], g.finished
    g.finished = lambda tid: (calls.append(tid), finished(tid))[1]
    eng = ClaudeSDKEngine(g, proj, cli_path=info.cli_path, max_turns=3)
    task = "Use the Write tool to create note.txt containing the word hello. Do not use any other tool, then stop."
    async for ev in run_task(eng, task, log):
        if isinstance(ev, ApprovalNeeded):
            asked.append(ev)
            ev.approve() if ev.tool == "Write" and str(ev.input.get("file_path", "")).endswith("note.txt") else ev.deny()
    await eng.close()
    log.close()
    assert asked and "hello" in (proj / "note.txt").read_text()
    assert len(calls) >= 2 and calls[0] == calls[1]  # the hook, then the tool result
    assert not undo.undo_task(proj).skipped and not (proj / "note.txt").exists()


# -- UI -------------------------------------------------------------------------------

async def _repl(project, log, lines, script):
    g = PermissionGate(project, log)
    out = io.StringIO()
    feed = list(lines)

    async def rl():
        return feed.pop(0) + "\n" if feed else None

    await Repl(FakeEngine(g, script(g)), log, PlainInput(rl, out), out, gate=g).loop()
    return out.getvalue()


async def test_repl_shows_changes_diff_and_undo(project, log):
    out = await _repl(project, log, ["go", "y", "y", ":diff", ":undo", ":undo", ":diff"], lambda g: [
        write(g, "src/a.py", "x = 2\n"), write(g, "b.txt", "hi\n")])
    assert "changed: b.txt, src/a.py" in out
    assert "src/a.py  +1 -1" in out and "+x = 2" in out and "-x = 1" in out
    assert "undid 2 changes" in out and "nothing to undo" in out and "no changes to show" in out
    assert (project / "src/a.py").read_text() == "x = 1\n" and not (project / "b.txt").exists()


async def test_diff_never_sends_control_characters_to_the_terminal(project, log):
    (project / "evil.txt").write_text("a\x1b[2Jb\n")
    out = await _repl(project, log, ["go", "y", ":diff"], lambda g: [write(g, "evil.txt", "fine\n")])
    assert "\x1b[2J" not in out and "\\x1b[2J" in out
