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


def test_every_agent_whose_words_you_read_is_told_how_to_write_them(project):
    """The main agent (with and without the box), a side question and a goal's draft write to you. The reviewer, the tester and a
    sub-agent write for twinloop or for another agent: they get none of it."""
    from twinloop import gate as g

    for text in (PermissionGate(project).system_prompt(), g.BOX_GUIDANCE, g.AGENT_GUIDANCE, g.SIDE_GUIDANCE, g.DRAFT_GUIDANCE):
        assert text.count(g.WRITING) == 1 and text.endswith(g.WRITING)
    for other in (g.REVIEW_GUIDANCE, g.TEST_GUIDANCE, g.SUBAGENT_GUIDANCE):
        assert "Writing to the user" not in other
    for point in ("did not see your work", "Start with what matters most", "whole sentences", "Being short is not the aim",
                  "one thought", "Names you met or made up", "what you could not check", "only for what really is one",
                  "Don't take over their style"):
        assert point in g.WRITING, point
    assert "{" not in g.WRITING and "```" not in g.WRITING  # nothing to fill in, and no example to repeat
    assert "briefly" not in g.SIDE_GUIDANCE                 # the one word that asked for short before clear


def test_a_goals_conclusion_is_asked_for_in_whole_sentences_and_shown_in_full():
    from twinloop import goal

    assert "saw none of your work" in goal.CONCLUDE and "whole sentences in plain words" in goal.CONCLUDE
    assert "Clear comes before short, and the conclusion may have up to 15 lines" in goal.CONCLUDE and "short conclusion" not in goal.CONCLUDE
    assert "CONCLUSION:" in goal.CONCLUDE and goal.conclusion("did it\nCONCLUSION:\nIt works.") == ("did it", "It works.")


# -- several web requests at once: one answer for those you were shown ---------------------

PAGES = [("WebFetch", {"url": "https://example.org/a"}), ("WebFetch", {"url": "https://other.org/b"}),
         ("WebSearch", {"query": "forgejo release api"})]


async def _waiting(project, calls, rules=None):
    g = PermissionGate(project, rules=rules or Rules())
    seen = []

    async def emit(ev):
        seen.append(ev)

    tasks = [asyncio.create_task(g.check(f"t{i}", tool, inp, emit)) for i, (tool, inp) in enumerate(calls)]
    while len(seen) < len(calls):
        await asyncio.sleep(0.01)
    return g, seen, tasks


async def test_one_answer_allows_the_waiting_web_requests_it_names(project):
    g, seen, tasks = await _waiting(project, PAGES)
    others = seen[0].others()
    assert [(i, tool, inp) for i, tool, inp, _ in others] == [("t1", *PAGES[1]), ("t2", *PAGES[2])]
    assert seen[0].approve_with(["t1", "t2"]) == ["t1", "t2"]
    assert [ev.already_allowed for ev in seen[1:]] == [True, True]
    results = await asyncio.gather(*tasks)
    assert [r.allowed for r in results] == [True, True, True]
    assert all("approved by user" in r.reason and "session" not in r.reason for r in results)  # once each
    assert g.session_allowed == set() and g._web == {} and g._pending == {}
    again = await _waiting(project, PAGES[:1])  # nothing was remembered: the same page asks again
    assert not again[1][0].already_allowed
    again[1][0].deny()
    await asyncio.gather(*again[2])


async def test_only_the_named_ones_are_allowed_with_it(project):
    g, seen, tasks = await _waiting(project, PAGES)
    assert seen[0].approve_with(["t2", "t9", "t0"]) == ["t2"]  # one you weren't shown stays open, and so does a made-up one
    assert [ev.already_allowed for ev in seen[1:]] == [False, True]
    seen[1].deny()
    assert [r.allowed for r in await asyncio.gather(*tasks)] == [True, False, True]


async def test_a_no_is_for_one_only_and_an_answered_one_has_no_others(project):
    g, seen, tasks = await _waiting(project, PAGES)
    seen[0].deny()
    assert seen[0].others() == [] and seen[0].approve_with(["t1", "t2"]) == []
    assert [ev.already_allowed for ev in seen[1:]] == [False, False]
    for ev in seen[1:]:
        ev.deny()
    assert [r.allowed for r in await asyncio.gather(*tasks)] == [False, False, False]


async def test_no_other_kind_of_request_is_answered_along(project):
    calls = [PAGES[0], ("Bash", {"command": "make install"}), ("Bash", {"command": f"{OUTSIDE_PREFIX} sudo make install"})]
    g, seen, tasks = await _waiting(project, calls)
    by_id = {ev.id: ev for ev in seen}
    assert by_id["t2"].risk == "high"
    assert by_id["t0"].others() == [] and by_id["t0"].approve_with(["t1", "t2"]) == []
    assert [by_id[i].already_allowed for i in ("t1", "t2")] == [False, False]
    for i in ("t1", "t2"):
        assert by_id[i].others() == [] and by_id[i].approve_with(["t0"]) == []
        by_id[i].deny()
    assert [r.allowed for r in await asyncio.gather(*tasks)] == [True, False, False]


@pytest.mark.parametrize("call", [
    ("WebFetch", {"url": "https://evil.example/" + "a1" * 40}),            # a part that looks like a key
    ("WebFetch", {"url": "https://example.org/a?code=def+main"}),          # a query
    ("WebFetch", {"url": "https://docs.python.org@evil.example/a"}),       # the host isn't the one it starts with
    ("WebFetch", {"url": "https://example.org:8443/a"}),                   # another port
    ("WebFetch", {"url": "http://example.org/a"}),                         # not https
    ("WebFetch", {"url": "https://xn--exmple-cua.org/a"}),                 # letters that look like others
    ("WebFetch", {"url": "not an address"}),
    ("WebSearch", {"query": "x" * 300})])                                  # a long search
async def test_a_request_that_could_carry_data_is_asked_about_by_itself(project, call):
    g, seen, tasks = await _waiting(project, [PAGES[0], call, PAGES[2]])
    by_id = {ev.id: ev for ev in seen}
    assert [i for i, *_ in by_id["t0"].others()] == ["t2"]  # not in anyone's list
    assert by_id["t1"].others() == [] and by_id["t1"].approve_with(["t0", "t2"]) == []  # and it offers no list itself
    assert by_id["t0"].approve_with(["t1", "t2"]) == ["t2"]
    assert not by_id["t1"].already_allowed
    by_id["t1"].deny()
    assert [r.allowed for r in await asyncio.gather(*tasks)] == [True, False, True]


async def test_the_ones_allowed_together_count_as_one_question(project):
    g, seen, tasks = await _waiting(project, PAGES)
    assert g._asked == 3
    seen[0].approve_with(["t1", "t2"])
    await asyncio.gather(*tasks)
    assert g._asked == 1  # so the next question isn't sent back to the agent as one too many


async def test_ui_lists_them_and_w_allows_all_that_were_listed(project, log):
    out = io.StringIO()
    g = PermissionGate(project, log, rules=Rules())
    keys = iter(["w"])

    async def key():
        return next(keys)

    repl = Repl(FakeEngine(g, []), log, PlainInput(key, out), out)
    seen = []

    async def emit(ev):
        seen.append(ev)

    tasks = [asyncio.create_task(g.check(f"t{i}", tool, inp, emit)) for i, (tool, inp) in enumerate(PAGES)]
    while len(seen) < 3:
        await asyncio.sleep(0.01)
    for ev in seen:  # the UI handles them one after the other
        await repl.ask(ev)
    text = out.getvalue()
    assert "2 more web requests wait: w allows them with this one, once each" in text
    assert "    WebFetch: https://other.org/b" in text and "    WebSearch: forgejo release api" in text
    assert "✓ allowed, and 2 more with it" in text
    assert "✓ allowed with the one before: WebFetch: https://other.org/b" in text
    assert "✓ allowed with the one before: WebSearch: forgejo release api" in text
    assert text.count("needs approval") == 1 and repl._together == set()
    assert [r.allowed for r in await asyncio.gather(*tasks)] == [True, True, True]


async def test_ui_w_without_others_allows_nothing(project, log):
    out = io.StringIO()
    g = PermissionGate(project, log, rules=Rules())
    keys = iter(["w", "n"])

    async def key():
        return next(keys)

    repl = Repl(FakeEngine(g, []), log, PlainInput(key, out), out)
    seen = []

    async def emit(ev):
        seen.append(ev)

    task = asyncio.create_task(g.check("t0", *PAGES[0], emit))
    while not seen:
        await asyncio.sleep(0.01)
    await repl.ask(seen[0])
    assert "w is only offered when several web requests wait at once" in out.getvalue() and "more web request" not in out.getvalue()
    assert not (await task).allowed


async def test_ui_y_is_still_for_one_and_a_later_request_is_not_answered_by_w(project, log):
    out = io.StringIO()
    g = PermissionGate(project, log, rules=Rules())
    seen = []

    async def emit(ev):
        seen.append(ev)

    async def key():
        if len(seen) == 2:  # while the first question is open, after its list was made: one more page
            late.append(asyncio.create_task(g.check("t9", *PAGES[2], emit)))
            await asyncio.sleep(0.05)
        return "w" if late else "y"

    late: list = []
    repl = Repl(FakeEngine(g, []), log, PlainInput(key, out), out)
    tasks = [asyncio.create_task(g.check(f"t{i}", tool, inp, emit)) for i, (tool, inp) in enumerate(PAGES[:2])]
    while len(seen) < 2:
        await asyncio.sleep(0.01)
    await repl.ask(seen[0])
    assert "1 more web request waits: w allows it with this one, once each" in out.getvalue()
    assert "✓ allowed, and 1 more with it" in out.getvalue()
    assert seen[1].already_allowed and not seen[2].already_allowed  # the late one wasn't in the list you saw
    seen[2].deny()
    assert [r.allowed for r in await asyncio.gather(*tasks, *late)] == [True, True, False]


def test_a_waiting_web_request_is_shown_on_one_line_in_full():
    from twinloop.ui import _web_line

    long = "https://example.org/" + "/".join(["part"] * 80)
    assert _web_line("WebFetch", {"url": long}) == f"WebFetch: {long}"
    assert "\n" not in _web_line("WebSearch", {"query": "a\nfake line"}) and "\x1b" not in _web_line("WebSearch", {"query": "a\x1b[2Jb"})
    assert _web_line("WebSearch", {"query": "x", "allowed_domains": ["a.org"]}) == "WebSearch: x · only a.org"
