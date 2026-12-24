"""Shared by several test files."""

import itertools
import subprocess
from pathlib import Path

from twinloop.events import ApprovalNeeded
from twinloop.gate import PermissionGate
from twinloop.rules import parse_rules

_ids = itertools.count()


def git(where, *args) -> str:
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout


def agent_edit(gate, path, text) -> None:
    """A change of the agent's that you weren't shown, as it comes out of the box."""
    tid, inp = f"edit-{next(_ids)}", {"file_path": str(path), "content": text}
    assert gate._back_up(tid, "Write", inp) is None
    p = Path(gate.project_root / path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    gate.finished(tid)


class Answers:
    """An emit() that answers approvals: yes, no, or for the session."""

    def __init__(self, yes=False, remember=False, sandbox=False):
        self.yes, self.how = yes, {"remember": remember, "sandbox": sandbox}
        self.seen: list[ApprovalNeeded] = []

    async def __call__(self, ev):
        if isinstance(ev, ApprovalNeeded):
            self.seen.append(ev)
            ev.approve(**self.how) if self.yes else ev.deny()


async def check(gate, tool, inp, yes=False, **how):
    """(the result, the question or None)"""
    asked = Answers(yes, **how)
    gate._asked = 0  # not the "you asked too often" reminder, which denies the 4th
    res = await gate.check(f"c{next(_ids)}", tool, inp, asked)
    return res, asked.seen[-1] if asked.seen else None


async def through_the_box(project, *commands, **perms):
    """Run commands in a box, then let the work out: (their output, what
    waits for a yes, everything bring_out() says)."""
    gate = PermissionGate(project, approval_timeout=5, rules=parse_rules(perms, "t"), box=True)
    await gate.fill_box()
    try:
        said = [(await gate.use("Bash", {"command": c}, Answers())).text for c in commands]
        res, _, _ = await gate.empty_box()
    finally:
        await gate.shop.close()
    return "\n".join(said), {h.path for h in res.held}, res
