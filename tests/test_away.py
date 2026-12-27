""":away (deny at once, list for later) and :approvals (what asked before)."""

import asyncio
import io
import json

import pytest

from twinloop.approvals import history
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.events import ApprovalNeeded
from twinloop.gate import AWAY, PermissionGate
from twinloop.inputs import PlainInput
from twinloop.rules import Rules
from twinloop.ui import Repl

ASKS = [
    ("Bash", {"command": "TWINLOOP_OUTSIDE=1 make"}),
    ("Bash", {"command": "git push"}),
    ("Bash", {"command": "sudo rm -rf /srv/x"}),
    ("WebFetch", {"url": "https://example.org/x", "prompt": "p"}),
    ("WebSearch", {"query": "x"}),
    ("Read", {"file_path": "/srv/other/file"}),
    ("Write", {"file_path": ".git/hooks/pre-commit", "content": "x"}),
    ("Mystery", {"a": 1}),
]


def push(cmd="git push"):
    return UseTool("Bash", {"command": cmd})


async def nobody(ev):
    raise AssertionError(f"asked: {ev}")


async def chat(project, log, answers, script, **kw):
    log.write("start", {"project": str(project.resolve())})
    out = io.StringIO()
    g = PermissionGate(project, log, rules=Rules(), **kw)
    feed = iter(answers)

    async def read():
        return next(feed, None)

    eng = FakeEngine(g, script)
    await Repl(eng, log, PlainInput(read, out), out, gate=g).loop()
    return eng, g, out.getvalue()


@pytest.mark.parametrize("tool, inp", ASKS)
async def test_away_denies_at_once_and_never_asks(project, log, tool, inp):
    g = PermissionGate(project, log, rules=Rules())
    g.set_away(True)
    r = await asyncio.wait_for(g.check("t", tool, inp, nobody), 10)
    assert not r.allowed and r.reason == AWAY and not g.was_approved("t")
    assert [(m.tool, m.input) for m in g.missed] == [(tool, inp)]


async def test_away_changes_nothing_else(project, log):
    (project / "a.txt").write_text("a")
    g = PermissionGate(project, log, rules=Rules(web="deny"))
    g.set_away(True)
    assert (await g.check("r", "Read", {"file_path": "a.txt"}, nobody)).allowed
    denied = await g.check("d", "WebFetch", {"url": "https://example.org/x", "prompt": "p"}, nobody)
    assert not denied.allowed and denied.reason != AWAY and g.missed == []  # never allowed: not worth a list entry


async def test_repeats_are_counted_and_no_reminder_gets_in_the_way(project, log):
    g = PermissionGate(project, log, rules=Rules())
    g.set_away(True)
    for i in range(6):
        assert (await g.check(f"t{i}", "Bash", {"command": "git push"}, nobody)).reason == AWAY
    assert [m.times for m in g.missed] == [6]


async def test_leaving_denies_what_is_waiting_and_a_late_yes_does_nothing(project, log):
    g = PermissionGate(project, log, rules=Rules())
    seen = []

    async def emit(ev):
        seen.append(ev)

    waiting = [asyncio.create_task(g.check(f"t{i}", "Bash", {"command": c}, emit))
               for i, c in enumerate(("git push", "git push origin main"))]
    while len(seen) < 2:
        await asyncio.sleep(0.01)
    g.set_away(True)
    for ev in seen:
        ev.approve(remember=True)
    assert [r.reason for r in await asyncio.gather(*waiting)] == [AWAY, AWAY]
    assert len(g.missed) == 2 and not g.session_allowed


async def test_coming_back_approves_nothing(project, log):
    g = PermissionGate(project, log, rules=Rules())
    g.set_away(True)
    await g.check("t1", "Bash", {"command": "git push"}, nobody)
    g.set_away(False)
    seen = []

    async def emit(ev):
        seen.append(ev)
        ev.deny()

    for id_ in ("t1", "t2"):  # the same call again, and a new one
        assert not (await g.check(id_, "Bash", {"command": "git push"}, emit)).allowed
    assert len(seen) == 2 and all(isinstance(e, ApprovalNeeded) for e in seen)


async def test_step_limit_stops_at_once_while_away(project, log):
    g = PermissionGate(project, log, rules=Rules(), max_steps=1)
    g.set_away(True)
    await g.check("a", "Read", {"file_path": "x"}, nobody)
    r = await asyncio.wait_for(g.check("b", "Read", {"file_path": "x"}, nobody), 5)
    assert not r.allowed and g.limit_hit


async def test_away_in_the_ui(project, log):
    eng, g, out = await chat(project, log, [":away", ":away", "go", ":away off", ":away off", ":away on"],
                             [push(), push(), push("git push\x1b[2K origin")])
    assert not eng.executed and "needs approval" not in out and "\x1b[2K" not in out
    assert "already away" in out and "2 actions needed your approval" in out
    assert "welcome back" in out and "(2x)" in out and "you weren't away" in out and "usage" in out
    assert not g.away and g.missed == []


async def test_the_status_line_says_you_are_away(project, log):
    g = PermissionGate(project, log, rules=Rules())
    r = Repl(FakeEngine(g, []), log, PlainInput(None, io.StringIO()), io.StringIO(), gate=g)
    assert "AWAY" not in r.toolbar()
    r.cmd_away("")
    assert "AWAY" in r.toolbar()
    r.cmd_away("")  # no toggle: typed twice, you are still away
    assert "AWAY" in r.toolbar()
    r.cmd_away("off")
    assert "AWAY" not in r.toolbar()


async def test_approvals_lists_what_asked_and_the_answers(project, log):
    script = [push("git push a"), push("git push b"), push("git push c")]
    _, _, out = await chat(project, log, [":approvals", "go", "y", "n", "e", "not now", ":away", "go", ":approvals",
                                          ":approvals x"], script)
    assert "nothing has asked" in out and "usage" in out
    past = history(log.path.parent, project)
    assert [(p.input["command"][-1], p.answer) for p in past][:3] == [("a", "allowed"), ("b", "denied"), ("c", "denied")]
    assert all(p.waited is not None and p.why for p in past[:3])
    assert all(p.answer == "not asked (away)" for p in past[3:])
    assert "✓ allowed" in out and "✗ denied" in out


async def test_no_answer_and_leaving_are_told_apart(project, log):
    log.write("start", {"project": str(project.resolve())})
    g = PermissionGate(project, log, rules=Rules(), approval_timeout=0.05)

    async def emit(ev):
        log.event(ev)

    await g.check("t1", "Bash", {"command": "git push"}, emit)
    g.approval_timeout = 10
    task = asyncio.create_task(g.check("t2", "Bash", {"command": "git push"}, emit))
    while not g._pending:
        await asyncio.sleep(0.01)
    g.set_away(True)
    await task
    assert [p.answer for p in history(log.path.parent, project)] == ["no answer", "not asked (away)"]


def test_history_survives_broken_logs_and_skips_other_projects(project, tmp_path):
    logs = tmp_path / "logs2"
    logs.mkdir()
    ask = {"type": "event", "kind": "approval_needed", "id": "1", "tool": "Bash", "input": {"command": "x"}, "reason": "r"}

    def write(name, *recs):
        (logs / name).write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in recs))

    here = {"type": "start", "project": str(project.resolve())}
    write("1.jsonl", {"type": "start", "project": "/elsewhere"}, ask)
    write("2.jsonl", "{cut off", ask)
    write("3.jsonl", here, {**ask, "input": "odd", "ts": "bad"}, '{"type": "event", "kind": "approval_needed"')
    write("4.jsonl", here, *[{**ask, "id": str(i)} for i in range(30)])
    (logs / "5.jsonl").write_bytes(b"\xff\xfe\x00")
    assert len(history(logs, project)) == 20 and len(history(logs, project, 200)) == 31
    assert history(tmp_path / "none", project) == []
