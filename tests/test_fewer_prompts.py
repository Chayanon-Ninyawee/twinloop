"""Asking less often without missing anything: known documentation sites, the
rest of its own long results, and requests identical to one you just allowed
for the session."""

import asyncio
import io
import os

import pytest

from tests.helpers import agent_edit
from twinloop.engines.claude_sdk import _results_dir
from twinloop.engines.fake import FakeEngine
from twinloop.events import ApprovalNeeded
from twinloop.gate import PermissionGate
from twinloop.inputs import PlainInput
from twinloop.policy import OUTSIDE_PREFIX, Verdict, decide
from twinloop.rules import DOC_SITES, Rules, parse_rules
from twinloop.ui import Repl


# -- asking less often, without missing anything --------------------------------------------

def _asker(yes, remember=False):
    async def emit(ev):
        emit.seen.append(ev)
        ev.approve(remember=remember) if yes else ev.deny()

    emit.seen = []
    return emit


async def test_after_three_prompts_the_next_is_sent_back_once(project):
    g = PermissionGate(project, rules=Rules())
    emit = _asker(True)

    async def search(n):
        return await g.check(f"t{n}", "WebSearch", {"query": str(n)}, emit)

    for n in range(3):
        assert (await search(n)).allowed
    r = await search(3)
    assert not r.allowed and "run it again" in r.reason and len(emit.seen) == 3
    assert (await search(4)).allowed and len(emit.seen) == 4  # still needed: you're asked
    g.start_run()
    for n in range(5, 8):
        assert (await search(n)).allowed


async def test_session_approval_of_a_command_lapses_when_code_changes(project):
    g = PermissionGate(project, rules=Rules())
    emit = _asker(True, remember=True)
    cmd = {"command": f"{OUTSIDE_PREFIX} make test"}

    async def run(n):
        assert (await g.check(f"r{n}", "Bash", cmd, emit)).allowed
        return len(emit.seen)


    assert await run(1) == 1 and await run(2) == 1
    agent_edit(g, "NOTES.md", "x")  # nothing runs it
    assert await run(3) == 1
    agent_edit(g, "src/a.py", "x")
    assert await run(4) == 2 and emit.seen[-1].changes and emit.seen[-1].risk == "medium"
    assert await run(5) == 2  # you saw that change
    agent_edit(g, "Makefile", "x")
    assert await run(6) == 3 and emit.seen[-1].risk == "high" and not emit.seen[-1].can_remember


# -- documentation sites --------------------------------------------------------------

def fetch(url, root, **perms):
    return decide("WebFetch", {"url": url}, root, parse_rules(perms, "t")).verdict


def test_known_docs_do_not_ask(project):
    assert fetch("https://docs.python.org/3/library/os.html", project) is Verdict.ALLOW
    assert fetch("https://code.claude.com/docs/en/hooks", project) is Verdict.ALLOW
    assert fetch("https://docs.python.org/3/", project, web="ask") is Verdict.ASK
    assert fetch("https://docs.python.org/3/", project, web="deny") is Verdict.DENY
    assert fetch("https://docs.python.org/3/", project, ask=["WebFetch(docs.python.org)"]) is Verdict.ASK
    assert decide("WebSearch", {"query": "x"}, project, Rules()).verdict is Verdict.ASK
    assert not {"github.com", "docs.rs", "stackoverflow.com", "pypi.org"} & DOC_SITES


@pytest.mark.parametrize("url", [
    "https://evil.com/?q=docs.python.org", "https://docs.python.org.evil.com/", "https://x.docs.python.org/",
    "http://docs.python.org/", "https://docs.python.org:8443/", "https://docs.python.org@evil.com/",
    "https://evil.com\\@docs.python.org/", "https://evil.com#docs.python.org", "docs.python.org/3",
])
def test_lookalikes_of_docs_sites_ask(project, url):
    assert fetch(url, project) is Verdict.ASK


# -- the rest of a long result ----------------------------------------------------------

async def test_own_long_results_are_readable_and_nothing_next_to_them(project, tmp_path):
    top = tmp_path / "claude" / "s1" / "tool-results"
    top.mkdir(parents=True)
    (top / "r.txt").write_text("x")
    (top / "sub").mkdir()
    (top / "sub/x.txt").write_text("x")
    secret = tmp_path / "secret.txt"
    secret.write_text("x")
    (tmp_path / "claude/s2.jsonl").write_text("x")
    os.symlink(secret, top / "link.txt")
    os.link(secret, top / "hard.txt")
    g = PermissionGate(project, rules=Rules())
    asked = []

    async def emit(ev):
        asked.append(ev.id)
        ev.deny()

    async def ok(tool, inp):
        return (await g.check(f"t{g.steps}", tool, inp, emit)).allowed

    assert not await ok("Read", {"file_path": str(top / "r.txt")})  # no engine said where they are
    g.results_dir = str(top)
    assert await ok("Read", {"file_path": str(top / "r.txt")})
    assert await ok("Grep", {"path": str(top / "r.txt"), "pattern": "x"})
    for p in (top, top / "link.txt", top / "hard.txt", top / "sub/x.txt", top / "../../s2.jsonl", top / "none.txt", secret):
        assert not await ok("Read", {"file_path": str(p)}), p
    assert not await ok("Grep", {"path": str(top), "pattern": "x"})
    assert not await ok("Write", {"file_path": str(top / "r.txt"), "content": "y"})


def test_results_folder_comes_from_the_cli_fields():
    base = {"session_id": "abc", "transcript_path": "/h/.claude/projects/p/abc.jsonl"}
    assert _results_dir(base) == "/h/.claude/projects/p/abc/tool-results"
    for bad in ({"transcript_path": "/x"}, {"transcript_path": "p/abc.jsonl"}, {"session_id": ""}, {"session_id": None},
                {"transcript_path": "/h/../abc.jsonl"}):
        assert _results_dir({**base, **bad}) is None


# -- the same request twice at once ---------------------------------------------------------

async def _parallel(project, calls, answer):
    g = PermissionGate(project, rules=Rules())
    seen = []

    async def emit(ev):
        seen.append(ev)

    tasks = [asyncio.create_task(g.check(f"t{i}", tool, inp, emit)) for i, (tool, inp) in enumerate(calls)]
    while len(seen) < len(calls):
        await asyncio.sleep(0.01)
    answer(seen[0])
    already = [ev.already_allowed for ev in seen[1:]]  # at once: before the UI shows the next one
    for ev in seen[1:]:
        ev.deny()
    return already, [r.allowed for r in await asyncio.gather(*tasks)]


async def test_allowing_for_the_session_answers_the_same_waiting_requests(project):
    page = lambda n, host="example.org": ("WebFetch", {"url": f"https://{host}/{n}"})  # noqa: E731
    calls = [page(1), page(2), page(3, "other.org")]
    already, allowed = await _parallel(project, calls, lambda ev: ev.approve(remember=True))
    assert already == [True, False] and allowed == [True, True, False]
    already, allowed = await _parallel(project, calls, lambda ev: ev.approve())  # once means once
    assert already == [False, False] and allowed == [True, False, False]
    already, allowed = await _parallel(project, calls, lambda ev: ev.deny())
    assert already == [False, False] and allowed == [False, False, False]


async def test_high_risk_requests_are_never_answered_along(project):
    cmd = ("Bash", {"command": f"{OUTSIDE_PREFIX} sudo make install"})
    already, allowed = await _parallel(project, [cmd, cmd], lambda ev: ev.approve(remember=True))
    assert already == [False] and allowed == [True, False]


async def test_ui_shows_the_second_one_as_allowed_without_a_prompt(project, log):
    out = io.StringIO()
    g = PermissionGate(project, log, rules=Rules())
    repl = Repl(FakeEngine(g, []), log, PlainInput(lambda: None, out), out)
    fut = asyncio.get_running_loop().create_future()
    ev = ApprovalNeeded("t", "WebFetch", {"url": "https://example.org"}, "r", can_remember=True, _future=fut)
    ev.approve(remember=True)
    await repl.ask(ev)  # would fail on reading an answer
    assert "same as the one before" in out.getvalue() and "needs approval" not in out.getvalue()

def test_the_agent_is_told_what_waits_for_you(project):
    text = PermissionGate(project).system_prompt()
    assert "never push" in text.lower() and "commit only if" in text.lower()




def test_the_agent_is_told_where_what_you_copy_goes(project):
    """Only a code block is shown without line breaks and spaces of twinloop's own. Not for the reviewer, the tester or a draft: nobody reads theirs to copy."""
    from twinloop import gate as g

    for text in (PermissionGate(project).system_prompt(), g.BOX_GUIDANCE, g.AGENT_GUIDANCE):
        assert "meant to copy" in text and "fenced code block (```)" in text
    for other in (g.REVIEW_GUIDANCE, g.TEST_GUIDANCE):
        assert "meant to copy" not in other
