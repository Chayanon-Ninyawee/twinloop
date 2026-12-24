"""`:goal draft`: reads only, proposes, and nothing is saved or started before your yes."""

import asyncio
import json
import os
import subprocess

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make, records
from twinloop.engines.fake import Fail, FakeEngine, Say, UseTool, Wait
from twinloop.goal import Saved


def files(root):
    """Every file with its contents, to see that nothing at all changed."""
    out = {}
    for folder, dirs, names in os.walk(root):
        for n in [*names, *dirs]:
            p = os.path.join(folder, n)
            out[p] = os.readlink(p) if os.path.islink(p) else open(p, "rb").read() if os.path.isfile(p) else None
    return out


# -- trying a check


@needs_bwrap
async def test_a_tried_check_leaves_nothing(gate, proj):
    await gate.run_check("true", 30)  # the empty places twinloop mounts things on
    before, mine, git = files(gate.box.tree), files(proj), files(gate.box.gits()[""])
    res = await gate.try_check("echo 1 > new; echo 2 > src/a.py; rm run.sh; echo hook > .git/hooks/post-commit; echo x > /tmp/left; "
                               "git -c user.name=a -c user.email=a@b commit -qam cheat && cat src/a.py; exit 7", 30)
    assert res.code == 7 and res.output.strip().endswith("2"), res
    for old, root in ((before, gate.box.tree), (mine, proj), (git, gate.box.gits()[""])):
        assert not dict(files(root).items() ^ old.items())
    assert (await gate.try_check("test ! -e /tmp/left && test ! -e new", 30)).passed
    _, changed = await gate.run_check("true", 30)
    assert not changed


@needs_bwrap
async def test_a_tried_check_gets_no_more_than_the_agent(gate):
    for bad in ("TWINLOOP_OUTSIDE=1 true", "true\nrm x", "", "x" * 3000, "echo \u202e"):
        with pytest.raises(ValueError):
            await gate.try_check(bad, 5)
    res = await gate.try_check("sleep 30", 0.3)
    assert res.code is None and "longer than" in res.why
