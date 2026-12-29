"""Shared by several test files."""

import itertools
import os
import re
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


def _parent(pid: int) -> int:
    return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])


def _of_another_worker(pid: int) -> bool:
    """Below another pytest worker (pytest-xdist), so not started by this test.
    Or it lost its parent and runs in a box of another worker's: when a box
    closes, what ran in it is without a parent for a moment, and a test that
    counts programs here at that moment took them for its own."""
    if "PYTEST_XDIST_WORKER" not in os.environ:
        return False
    first, me, all_workers = pid, os.getpid(), os.getppid()
    while pid > 1 and pid != me:
        if (up := _parent(pid)) == all_workers:
            return True
        pid = up
    return pid != me and _in_a_box_of_another_worker(first)


def _in_a_box_of_another_worker(pid: int) -> bool:
    """A box mounts folders of its test, and pytest-xdist names those after the
    worker (.../popen-gw3/...). Only what names other workers and not this one
    is theirs: all else may be ours, as before."""
    try:
        mounts = Path(f"/proc/{pid}/mountinfo").read_text(errors="replace")
    except PermissionError:
        return False  # not ours to look at, so nothing says whose it is
    whose = set(re.findall(r"/popen-(gw\d+)/", mounts))
    return bool(whose) and os.environ["PYTEST_XDIST_WORKER"] not in whose


def running() -> dict[str, bytes]:
    """Every program there is, pid -> command line, also in a box: it's below
    us in /proc. Only what other pytest workers started is left out. A program
    that lost its parent is in it, whoever started it, unless it is in a box
    of another worker's."""
    found = {}
    for p in Path("/proc").glob("[0-9]*"):
        while True:
            try:
                line = (p / "cmdline").read_bytes()
            except OSError:
                break  # it ended
            if not line:
                break  # it is ending (or the kernel's own): it has no name to be found by, and nothing more can be read of it
            try:
                if not _of_another_worker(int(p.name)):
                    found[p.name] = line
                break
            except OSError:
                continue  # it or one above it ended just now, so look again
    return found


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


# The smallest file Read takes for a picture (1×1; box_helper.picture looks at the start and the end, not at the pixels).
PNG = b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x01\0\0\0\x01\x08\x02\0\0\0\x90wS\xde\0\0\0\0IEND\xaeB`\x82"
