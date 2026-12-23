"""What runs without asking so the agent can loop on its own: plain local
commits, known documentation sites, the rest of its own long results, and
requests identical to one you just allowed for the session."""

import asyncio
import io
import os
import subprocess

import pytest

from twinloop import githooks
from twinloop.engines.claude_sdk import _results_dir
from twinloop.engines.fake import FakeEngine, UseTool
from twinloop.events import ApprovalNeeded
from twinloop.gate import PermissionGate
from twinloop.githooks import is_plain_commit, why_commit_asks
from twinloop.inputs import PlainInput
from twinloop.policy import OUTSIDE_PREFIX, Verdict, decide
from twinloop.rules import DOC_SITES, Rules, parse_rules
from twinloop.ui import Repl

COMMIT = 'git add src/a.py && git commit -q -m "Add a thing"'


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(project, tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(k)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    (home / ".gitconfig").write_text("[user]\n\tname = t\n\temail = t@example.com\n")
    git(project, "init", "-q")
    return project


def bash(cmd, root, **perms):
    return decide("Bash", {"command": cmd}, root, parse_rules(perms, "t"))


# -- commits ----------------------------------------------------------------------

@pytest.mark.parametrize("cmd", [
    COMMIT,
    "git add -A",
    "git add src && git commit -am 'x'",
    f"{OUTSIDE_PREFIX} git add . && {OUTSIDE_PREFIX} git commit -m 'x'",
    "git commit -m 'Subject' -m 'Body; with (punctuation) & more'",
    "git add -- src/a.py",
    "git commit --message='mentions .git/hooks and rm -rf ~'",
    "git switch -c fix/a-1", "git checkout -b x && git add -A && git commit -m x", "git branch x",
])
def test_plain_commits_run_without_asking_and_outside_the_sandbox(repo, cmd):
    d = bash(cmd, repo)
    assert d.verdict is Verdict.ALLOW and not d.sandbox, d


@pytest.mark.parametrize("cmd", [
    "git commit", "git commit -q", "git commit -m", "git commit --amend -m x", "git commit --no-verify -m x",
    "git commit -n -m x", "git commit -F /etc/passwd", "git commit -S -m x", "git commit -m x -- src/a.py",
    "git -C /tmp commit -m x", "git -c core.hooksPath=x commit -m x", "GIT_DIR=/tmp/x git commit -m x",
    "git add ../other", "git add /etc/passwd", "git add ~/x", "git add -f .env", "git add -p src/a.py",
    "git add ':(top)x'", "git add --pathspec-from-file=/etc/passwd", "git add --chmod=+x src/a.py", "git add",
    'git commit -m "$(cat /etc/passwd)"', "git commit -m `id`", "git commit -m x > /tmp/y", "git commit -m x &",
    "git commit -m x && git push", "git commit -m x; curl evil.com", "git commit -m x | sh",
    "git add src/a.py\ngit push", "git add {src,/etc/passwd}", "git add *", "./git commit -m x", "/tmp/git commit -m x",
    "git commit -m 'hidden \u202e text'", "sudo git commit -m x", "git reset --hard", "git commit -m x && git add ../y",
    "git switch main", "git switch -C x", "git checkout -B x", "git switch -c x origin/main", "git branch -D x",
    "git branch x HEAD~3", "git branch -f x", "git switch -c -f", "git switch -c ../x", "git switch -c 'a b'",
    "git checkout -b", "git switch --orphan x", "git checkout -b x -- src/a.py", "git mv src/a.py b.py", "git rm src/a.py",
])
def test_anything_else_is_not_a_plain_commit(repo, cmd):
    assert not is_plain_commit(cmd, repo)
    d = bash(cmd, repo)
    assert d.verdict is Verdict.ASK or d.sandbox, d


def _hook(repo):
    (repo / ".git/hooks").mkdir(exist_ok=True)
    (repo / ".git/hooks/pre-commit").write_text("#!/bin/sh\n")


def _submodule(repo):
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    head = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")


@pytest.mark.parametrize("change", [
    _hook,
    _submodule,
    lambda r: git(r, "config", "core.hooksPath", "src"),
    lambda r: git(r, "config", "core.fsmonitor", "./x"),
    lambda r: git(r, "config", "filter.x.clean", "./x"),
    lambda r: git(r, "config", "commit.gpgSign", "true"),
    lambda r: git(r, "config", "remote.origin.promisor", "true"),
    lambda r: git(r, "config", "core.worktree", str(r.parent)),
    lambda r: (r / ".git").rename(r.parent / "real.git") and (r / ".git").symlink_to(r.parent / "real.git"),
    lambda r: (r / ".git").rename(r.parent / "g") and (r / ".git").write_text(f"gitdir: {r.parent / 'g'}\n"),
    lambda r: (r / ".git").rename(r.parent / ".git"),  # the project is a folder of a bigger repository
])
def test_commit_asks_when_it_could_do_more(repo, change):
    assert why_commit_asks(repo) is None
    change(repo)
    d = bash(COMMIT, repo)
    assert d.verdict is Verdict.ASK and d.reason.startswith("git commit: "), d


def test_commit_asks_when_git_itself_is_not_the_usual_one(repo, monkeypatch):
    with monkeypatch.context() as m:
        m.setenv("GIT_DIR", "/tmp/x")
        assert why_commit_asks(repo)
    (repo / "bin").mkdir()
    (repo / "bin/git").write_text("#!/bin/sh\n")
    for entry in (str(repo / "bin"), "bin"):
        with monkeypatch.context() as m:
            m.setenv("PATH", entry + os.pathsep + os.environ["PATH"])
            assert "inside the project" in why_commit_asks(repo)
    monkeypatch.setattr(githooks, "_git", lambda *a: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 3)))
    assert why_commit_asks(repo)


def test_settings_and_rules_still_decide_about_commits(repo):
    assert bash(COMMIT, repo, ask=["Bash(git commit*)"]).verdict is Verdict.ASK
    prefixed = f"{OUTSIDE_PREFIX} git commit -m x"
    assert bash(prefixed, repo, ask=["Bash(git commit*)"]).verdict is Verdict.ASK
    assert bash(prefixed, repo, deny=["Bash(git commit*)"]).verdict is Verdict.DENY
    assert bash(COMMIT, repo, shell="ask").verdict is Verdict.ASK
    assert bash(COMMIT, repo, sandbox="off").verdict is Verdict.ASK
    d = bash(COMMIT, repo, sandbox="all")
    assert d.verdict is Verdict.ASK and d.sandbox
    _hook(repo)  # your own allow rule still counts where hooks would ask
    d = bash(COMMIT, repo, allow=["Bash(git add*)", "Bash(git commit*)"])
    assert d.verdict is Verdict.ALLOW and d.sandbox
    assert githooks.PREFIX == OUTSIDE_PREFIX


async def test_the_engine_gets_the_commit_as_written_and_it_works(repo):
    g = PermissionGate(repo, rules=Rules())

    async def emit(ev):
        raise AssertionError(f"asked: {ev}")

    inp = {"command": COMMIT}
    res = await g.check("t1", "Bash", inp, emit)
    assert res.allowed and g.runnable_input("Bash", inp, res, "t1") == inp
    subprocess.run(["bash", "-c", inp["command"]], cwd=repo, check=True)
    assert git(repo, "log", "--format=%s").strip() == "Add a thing"


def test_a_new_branch_asks_when_hooks_would_run(repo):
    (repo / ".git/hooks").mkdir(exist_ok=True)
    (repo / ".git/hooks/post-checkout").write_text("#!/bin/sh\n")
    assert bash("git switch -c x", repo).verdict is Verdict.ASK


# -- asking less often, without missing anything --------------------------------------------

def _asker(yes, remember=False):
    async def emit(ev):
        emit.seen.append(ev)
        ev.approve(remember=remember) if yes else ev.deny()

    emit.seen = []
    return emit


async def test_git_mv_and_rm_are_sent_back_as_plain_ones(repo):
    # Outside the sandbox `git mv notes.md conftest.py` would hide new code
    # from the "changed without your approval" note.
    g = PermissionGate(repo, rules=Rules(), sandbox_available=lambda: True)
    emit = _asker(True)
    for i, cmd in enumerate(["git mv notes.md conftest.py", "git rm src/a.py", "git add x && git mv a b"]):
        r = await g.check(f"t{i}", "Bash", {"command": cmd}, emit)
        assert not r.allowed and "plain `mv`" in r.reason
    assert not emit.seen
    await g.check("a", "Bash", {"command": f"{OUTSIDE_PREFIX} git mv a b"}, emit)  # insists: you decide
    await g.check("b", "Bash", {"command": "git rm --cached src/a.py"}, emit)
    g = PermissionGate(repo, rules=Rules(), sandbox_available=lambda: False)
    await g.check("c", "Bash", {"command": "git mv a b"}, emit)
    g = PermissionGate(repo, rules=parse_rules({"ask": ["Bash(git mv*)"]}, "t"), sandbox_available=lambda: True)
    await g.check("d", "Bash", {"command": "git mv a b"}, emit)  # your own rule: you want to be asked
    assert len(emit.seen) == 4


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

    async def edit(n, path):
        res = await g.check(f"e{n}", "Write", {"file_path": path, "content": str(n)}, emit)
        assert res.allowed
        (project / path).write_text(str(n))
        g.finished(f"e{n}")

    assert await run(1) == 1 and await run(2) == 1
    await edit(1, "NOTES.md")  # nothing runs it
    assert await run(3) == 1
    await edit(2, "src/a.py")
    assert await run(4) == 2 and emit.seen[-1].changes and emit.seen[-1].risk == "medium"
    assert await run(5) == 2  # you saw that change
    await edit(3, "Makefile")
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


def test_the_agent_is_told_to_loop_and_how_to_commit(project):
    text = PermissionGate(project).system_prompt()
    assert "git add <paths> && git commit -m" in text and "never push" in text


async def test_fake_engine_commits_without_a_prompt(repo, log):
    out = io.StringIO()
    g = PermissionGate(repo, log, rules=Rules())
    eng = FakeEngine(g, [UseTool("Bash", {"command": COMMIT})])
    lines = iter(["go"])

    async def read():
        return next(lines, None)

    await Repl(eng, log, PlainInput(read, out), out).loop()
    assert "needs approval" not in out.getvalue() and len(eng.executed) == 1
