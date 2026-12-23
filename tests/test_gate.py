import asyncio
import json

import pytest

from twinloop.events import ApprovalNeeded
from twinloop.gate import PermissionGate
from twinloop.log import EventLog
from twinloop.policy import Decision, Verdict


def answering(answer):
    """emit() that answers approvals like a UI would: True/False/None(ignore)/'raise'."""
    seen = []

    async def emit(ev):
        seen.append(ev)
        if isinstance(ev, ApprovalNeeded):
            if answer == "raise":
                raise RuntimeError("ui crashed")
            if answer is True:
                ev.approve()
            elif answer is False:
                ev.deny()

    emit.seen = seen
    return emit


async def test_allow_needs_no_prompt(project, log):
    g = PermissionGate(project, log)
    emit = answering(None)
    r = await g.check("t1", "Read", {"file_path": "src/a.py"}, emit)
    assert r.allowed and emit.seen == []


@pytest.mark.parametrize("answer,allowed", [(True, True), (False, False), ("raise", False)])
async def test_ask_uses_answer_and_errors_deny(project, log, answer, allowed):
    g = PermissionGate(project, log)
    r = await g.check("t1", "Bash", {"command": "git commit -qm x"}, answering(answer))
    assert r.allowed is allowed


async def test_no_answer_times_out_to_deny(project, log):
    g = PermissionGate(project, log, approval_timeout=0.05)
    r = await g.check("t1", "Edit", {"file_path": ".husky/pre-commit"}, answering(None))
    assert not r.allowed and "no answer" in r.reason


async def test_policy_exception_denies(project, log):
    def broken(*_):
        raise ValueError("bug")

    g = PermissionGate(project, log, policy=broken)
    r = await g.check("t1", "Read", {"file_path": "src/a.py"}, answering(True))
    assert not r.allowed and "policy error" in r.reason


async def test_garbage_verdict_denies(project, log):
    g = PermissionGate(project, log, policy=lambda *_: Decision("maybe", "?"))  # type: ignore[arg-type]
    r = await g.check("t1", "Read", {"file_path": "src/a.py"}, answering(True))
    assert not r.allowed


async def test_policy_deny_is_not_promptable(project, log):
    g = PermissionGate(project, log)
    emit = answering(True)
    r = await g.check("t1", "Read", {"file_path": "~/.claude/.credentials.json"}, emit)
    assert not r.allowed and emit.seen == []


async def test_deny_pending_answers_open_prompts(project, log):
    g = PermissionGate(project, log)

    async def emit(ev):
        pass

    task = asyncio.create_task(g.check("t1", "Bash", {"command": "git commit -qm x"}, emit))
    await asyncio.sleep(0.01)
    g.deny_pending()
    r = await task
    assert not r.allowed


async def test_step_limit(project, log):
    for answer in (False, None, "raise"):  # no, no answer, UI crash: all stop the task
        g = PermissionGate(project, log, max_steps=2, approval_timeout=0.05)
        emit = answering(answer)
        for i in range(2):
            assert (await g.check(f"t{i}", "Read", {"file_path": "src/a.py"}, emit)).allowed
        for tid in ("t8", "t9"):  # asks once, then everything is refused
            r = await g.check(tid, "Read", {"file_path": "src/a.py"}, emit)
            assert not r.allowed and g.limit_hit
        assert len(emit.seen) == 1
        g.start_run()
        assert (await g.check("t10", "Read", {"file_path": "src/a.py"}, emit)).allowed


async def test_step_limit_yes_allows_as_many_again(project, log):
    g = PermissionGate(project, log, max_steps=2)
    emit = answering(True)
    for i in range(6):
        assert (await g.check(f"t{i}", "Read", {"file_path": "src/a.py"}, emit)).allowed
    assert len(emit.seen) == 2 and not g.limit_hit  # at 3 and at 5
    assert not emit.seen[0].can_remember


async def test_step_limit_yes_does_not_approve_the_action(project, log):
    g = PermissionGate(project, log, max_steps=1)
    await g.check("t0", "Read", {"file_path": "src/a.py"}, answering(True))
    asked = []

    async def emit(ev):
        asked.append(ev.tool)
        ev.approve() if ev.tool == "Keep going?" else ev.deny()

    r = await g.check("t1", "Bash", {"command": "git commit -qm x"}, emit)
    assert not r.allowed and asked == ["Keep going?", "Bash"] and not g.limit_hit


async def test_parallel_calls_ask_about_the_limit_once(project, log):
    g = PermissionGate(project, log, max_steps=3)
    emit = answering(True)
    rs = await asyncio.gather(*(g.check(f"t{i}", "Read", {"file_path": "src/a.py"}, emit) for i in range(6)))
    assert all(r.allowed for r in rs) and len(emit.seen) == 1


async def test_second_check_of_same_id_reuses_approval_without_new_step(project, log):
    g = PermissionGate(project, log)
    assert (await g.check("t1", "Bash", {"command": "git commit -qm x"}, answering(True))).allowed
    assert g.was_approved("t1")
    emit = answering(False)
    assert (await g.check("t1", "Bash", {"command": "git commit -qm x"}, emit)).allowed
    assert emit.seen == [] and g.steps == 1


async def test_decisions_are_logged(project, log):
    g = PermissionGate(project, log)
    await g.check("t1", "Bash", {"command": "git commit -qm x"}, answering(False))
    recs = [json.loads(l) for l in log.path.read_text().splitlines()]
    assert recs[-1]["type"] == "decision" and recs[-1]["allowed"] is False


def test_log_refuses_to_live_inside_project(project):
    with pytest.raises(ValueError):
        EventLog(project / "logs", forbid_inside=project)


def test_default_log_dir_is_outside_repo(monkeypatch, tmp_path):
    from twinloop.log import default_log_dir
    monkeypatch.delenv("TWINLOOP_LOG_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert default_log_dir() == tmp_path / "state" / "twinloop" / "logs"
