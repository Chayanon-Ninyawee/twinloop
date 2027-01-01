"""What each goal made, and where that work is: the note twinloop keeps with the
list of goals, the `base` setting, "in main" by replaying, and `:goal merged`.
With the real gate, a real box and real git."""

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_box import GIT, needs_bwrap, private_state, proj, sh  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import bash, make
from twinloop import box_git, configfile, goalqueue, mainline, projectfile, protected
from twinloop.engines.fake import Say
from twinloop.protected import Reader
from twinloop.rules import LOCAL_FILE, PROJECT_FILE, Rules, RulesError

G = "git -c user.name=a -c user.email=a@b"
TWO = f"git switch -qc feat/x; echo 1 > a; git add a; {G} commit -qm one; echo 2 > b; git add b; {G} commit -qm two"


def git(proj, *args):  # noqa: F811
    return subprocess.run([*GIT, "-C", str(proj), *args], capture_output=True, text=True, check=True).stdout.strip()


def items(gate):  # noqa: F811
    return goalqueue.load(gate.box.dir)


async def goal(ui, text="make it"):
    await ui.command(f":goal {text}\ncheck: true")


async def listed(ui, out):
    """What `:goal` prints now."""
    at = len(out.getvalue())
    await ui.command(":goal")
    return out.getvalue()[at:]


def remote(proj, name="origin", branch="main", at="main"):  # noqa: F811
    """As after a fetch: the remote has this branch, and calls it its main one."""
    git(proj, "update-ref", f"refs/remotes/{name}/{branch}", at)
    git(proj, "symbolic-ref", f"refs/remotes/{name}/HEAD", f"refs/remotes/{name}/{branch}")


# -- the note ----------------------------------------------------------------------------------


@needs_bwrap
async def test_a_goal_s_commits_are_noted_with_their_branch(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash(TWO)])
    await goal(ui)
    assert "goal reached" in out.getvalue(), out.getvalue()
    (item,) = items(gate)
    one, two = git(proj, "rev-parse", "feat/x~1"), git(proj, "rev-parse", "feat/x")
    (entry,) = item.made
    assert entry["branch"] == "feat/x" and entry["old"] is None and entry["new"] == two and entry["commits"] == [one, two]
    assert goalqueue.own_branches(gate.box.dir) == {"feat/x": {"own": True, "tips": [two]}}
    assert item.waits == {} and item.merged == ""


@needs_bwrap
async def test_commits_on_two_branches_are_both_noted(gate, proj, log):  # noqa: F811
    ui, _ = make(gate, log, [bash(f"{TWO}; git switch -qc feat/y main; echo 3 > c; git add c; {G} commit -qm three")])
    await goal(ui)
    (item,) = items(gate)
    assert {e["branch"]: len(e["commits"]) for e in item.made} == {"feat/x": 2, "feat/y": 1}
    assert [e["new"] for e in item.made] == [git(proj, "rev-parse", "feat/x"), git(proj, "rev-parse", "feat/y")]
    assert set(goalqueue.own_branches(gate.box.dir)) == {"feat/x", "feat/y"}


@needs_bwrap
async def test_a_goal_without_commits_has_no_note(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash("echo 1 > a")])
    await goal(ui)
    assert (proj / "a").exists() and items(gate)[0].made == [] and goalqueue.own_branches(gate.box.dir) == {}
    text = await listed(ui, out)
    assert "branch " not in text and "in main" not in text and "measured against" not in text


@needs_bwrap
async def test_a_plain_task_is_not_noted(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash(TWO)])
    await ui.run_one("commit something")
    assert git(proj, "rev-parse", "feat/x")                    # the branch came out, as it does today
    assert items(gate) == [] and not (gate.box.dir / "branches.json").exists()
    ui.engine.scripts = [[bash(f"echo 3 > c; git add c; {G} commit -qm three")]]
    await goal(ui)                                             # a goal that goes on with it notes only its own commit
    (item,) = items(gate)
    assert [(e["branch"], len(e["commits"]), e["old"] is None) for e in item.made] == [("feat/x", 1, False)]
    assert goalqueue.own_branches(gate.box.dir)["feat/x"]["own"] is False      # twinloop didn't make it in a goal: it is left alone
    assert "branch feat/x (yours)" in await listed(ui, out)


@needs_bwrap
async def test_a_branch_twinloop_made_and_one_you_made(gate, proj, log):  # noqa: F811
    git(proj, "branch", "mine")
    ui, out = make(gate, log, [bash(f"git switch -q mine; echo 1 > a; git add a; {G} commit -qm one; git switch -qc its-own; echo 2 > b; git add b; {G} commit -qm two")])
    await goal(ui)
    known = goalqueue.own_branches(gate.box.dir)
    assert known["mine"]["own"] is False and known["its-own"]["own"] is True
    assert known["mine"]["tips"] == [git(proj, "rev-parse", "mine")] and known["its-own"]["tips"] == [git(proj, "rev-parse", "its-own")]
    text = await listed(ui, out)
    assert "branch mine (yours) · 1 commit" in text and "branch its-own (twinloop made it) · 1 commit" in text
    git(proj, "switch", "-q", "main")
    git(proj, "commit", "-q", "--allow-empty", "-m", "by you", "--no-verify")
    git(proj, "branch", "-f", "its-own", "main")               # you moved it: every place twinloop set it to is still known
    assert "branch its-own (twinloop made it) · the branch was changed since twinloop last set it" in await listed(ui, out)


@needs_bwrap
async def test_every_place_twinloop_set_a_branch_to_is_kept(gate, proj, log):  # noqa: F811
    ui, _ = make(gate, log, [bash(TWO)], [bash(f"echo 3 > c; git add c; {G} commit -qm three")])
    await goal(ui, "first")
    first = git(proj, "rev-parse", "feat/x")
    await goal(ui, "second")
    assert goalqueue.own_branches(gate.box.dir)["feat/x"] == {"own": True, "tips": [first, git(proj, "rev-parse", "feat/x")]}
    one, two = items(gate)
    assert [len(e["commits"]) for e in one.made] == [2] and [(e["old"], len(e["commits"])) for e in two.made] == [(first, 1)]


def test_a_commit_that_waited_is_noted_with_the_goal_that_made_it(tmp_path):
    """A commit that holds a file waiting for your yes comes out later, in another task: it is still that goal's."""
    a, b, c, d = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
    goalqueue.save(tmp_path, [goalqueue.Item("1", "first", "true", state=goalqueue.PASSED), goalqueue.Item("2", "second", "true", state=goalqueue.PASSED)])
    goalqueue.note_made(tmp_path, "1", {"moved": {}, "waits": {"refs/heads/feat": b}})
    assert goalqueue.load(tmp_path)[0].waits == {"refs/heads/feat": b} and goalqueue.load(tmp_path)[0].made == []
    goalqueue.note_made(tmp_path, "", {"moved": {"refs/heads/feat": [None, b, [a, b]]}, "waits": {}})      # after your yes, in a plain task
    first = goalqueue.load(tmp_path)[0]
    assert [(e["branch"], e["commits"]) for e in first.made] == [("feat", [a, b])] and first.waits == {}
    goalqueue.note_made(tmp_path, "1", {"moved": {}, "waits": {"refs/heads/feat": c}})
    goalqueue.note_made(tmp_path, "2", {"moved": {"refs/heads/feat": [b, d, [c, d]]}, "waits": {}})         # the next goal went on from it
    first, second = goalqueue.load(tmp_path)
    assert [e["commits"] for e in first.made] == [[a, b], [c]] and [(e["old"], e["commits"]) for e in second.made] == [(c, [d])]
    goalqueue.note_made(tmp_path, "", {"moved": {"refs/heads/other": [None, a, [a]]}, "waits": {}})         # a plain task's own commits: nobody's
    assert [len(i.made) for i in goalqueue.load(tmp_path)] == [2, 1] and "other" not in goalqueue.own_branches(tmp_path)


def test_a_damaged_note_is_left_out(tmp_path):
    (tmp_path / "queue.json").write_text(json.dumps([{"id": "1", "goal": "g", "check": "true", "merged": "yes", "waits": {"refs/heads/x": "zz"},
                                                     "made": [{"branch": "../x", "new": "a" * 40, "commits": []}, "text",
                                                              {"branch": "ok", "old": None, "new": "a" * 40, "commits": ["a" * 40]}]}]))
    (item,) = goalqueue.load(tmp_path)
    assert [e["branch"] for e in item.made] == ["ok"] and item.waits == {} and item.merged == ""
    (tmp_path / "branches.json").write_text(json.dumps({"ok": {"own": "yes", "tips": ["a" * 40, 7]}, "refs/../x": {"own": True, "tips": []}, "bad": 3}))
    assert goalqueue.own_branches(tmp_path) == {"ok": {"own": False, "tips": ["a" * 40]}}


# -- the base ----------------------------------------------------------------------------------


def test_the_base_setting_in_each_file_and_your_own_file_wins(proj):  # noqa: F811
    read = Reader(proj)
    assert read.base() == ("", "")
    (proj / PROJECT_FILE).write_text('[git]\nbase = "upstream/main"\n')
    assert read.base() == ("upstream/main", PROJECT_FILE)
    (proj / LOCAL_FILE).write_text('[git]\nbase = "mine/trunk"\nprotected = ["main"]\n')
    assert read.base() == ("mine/trunk", LOCAL_FILE) and read.now().names == ("main",)
    (proj / PROJECT_FILE).unlink()
    assert Reader(proj).base() == ("mine/trunk", LOCAL_FILE)
    (proj / LOCAL_FILE).write_text("[git\nbase =")             # a mistake keeps what the file last said
    assert read.base() == ("mine/trunk", LOCAL_FILE) and read.now().errors
    git(proj, "add", "-f", LOCAL_FILE)                         # your own file in git is not yours alone
    (proj / LOCAL_FILE).write_text('[git]\nbase = "mine/trunk"\n')
    assert Reader(proj).base() == ("", "")


@pytest.mark.parametrize("bad", [3, "", "refs/remotes/origin/main", "a..b", "-x", "origin/", "a b", ["origin/main"]])
def test_a_wrong_base_says_so(proj, bad):  # noqa: F811
    with pytest.raises(RulesError, match=r"cfg.toml: \[git\] base"):
        protected.parse({"base": bad}, "cfg.toml")
    text = f"[git]\nbase = {json.dumps(bad)}\n".encode()
    assert "[git] base" in projectfile.parsed(text, proj / PROJECT_FILE, Rules()).error


def test_the_shared_file_s_base_counts_at_once_and_the_start_names_it(proj):  # noqa: F811
    pf = projectfile.parsed(b'[git]\nbase = "upstream/main"\n', proj / PROJECT_FILE, Rules())
    assert pf.error == "" and pf.stricter == ("its main branch is upstream/main",) and not pf.wants and not pf.doors
    assert "base" in configfile.TEMPLATES[PROJECT_FILE] and "base" in configfile.TEMPLATES[LOCAL_FILE]


def test_your_user_config_refuses_the_base(tmp_path):
    from twinloop.ui import Repl

    with pytest.raises(RulesError, match=r"\[git\] belongs to one project"):
        protected.not_for_all({"base": "upstream/main"}, "cfg.toml")
    user = tmp_path / "config.toml"
    user.write_text('[git]\nbase = "upstream/main"\n')
    with pytest.raises(RulesError, match="belongs to one project"):
        Repl._user_rules(user)
    assert "base" not in configfile.TEMPLATES[configfile.USER]


def test_the_base_is_origin_s_main_branch_as_of_your_last_fetch(proj):  # noqa: F811
    remote(proj)
    git(proj, "commit", "-q", "--allow-empty", "-m", "ahead of the remote")
    found = mainline.base(proj, Reader(proj))
    assert (found.name, found.remote, found.said, found.why) == ("origin/main", True, "", "") and found.sha == git(proj, "rev-parse", "origin/main")
    assert found.sha != git(proj, "rev-parse", "main")
    assert "no fetch of yours is recorded" in found.about(time.time())
    fetch = proj / ".git" / "FETCH_HEAD"
    fetch.write_text("")
    os.utime(fetch, (time.time() - 7300, time.time() - 7300))
    assert mainline.base(proj).about(time.time()) == "in main or not: measured against origin/main as of your last fetch, 2 hours ago"
    git(proj, "pack-refs", "--all", "--prune")                 # a packed ref is read too
    assert mainline.base(proj).sha == found.sha
    git(proj, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")  # a remote added by hand has no HEAD: its main or master then
    assert mainline.base(proj).name == "origin/main"


def test_the_base_your_file_names(proj):  # noqa: F811
    remote(proj)
    git(proj, "commit", "-q", "--allow-empty", "-m", "theirs")
    remote(proj, "upstream", "trunk")
    (proj / LOCAL_FILE).write_text('[git]\nbase = "upstream/trunk"\n')
    found = mainline.base(proj, Reader(proj))
    assert (found.name, found.remote, found.said) == ("upstream/trunk", True, LOCAL_FILE) and found.sha == git(proj, "rev-parse", "upstream/trunk")
    assert "measured against upstream/trunk (.twinloop.local.toml)" in found.about(time.time())
    (proj / LOCAL_FILE).write_text('[git]\nbase = "main"\n')  # a branch of your own can be it
    found = mainline.base(proj, Reader(proj))
    assert (found.name, found.remote) == ("main", False) and "a branch of your own" in found.about(0)
    (proj / LOCAL_FILE).write_text('[git]\nbase = "upstream/gone"\n')
    found = mainline.base(proj, Reader(proj))
    assert not found.sha and "upstream/gone, which .twinloop.local.toml names as base under [git], isn't in your repository" in found.why
    assert found.about(0).startswith("twinloop can't tell what is in main: upstream/gone")


def test_without_a_remote_it_is_your_own_main_branch(proj, tmp_path):  # noqa: F811
    found = mainline.base(proj, Reader(proj))
    assert (found.name, found.remote, found.fetched) == ("main", False, None) and found.sha == git(proj, "rev-parse", "main")
    git(proj, "branch", "-m", "main", "trunk")
    assert "no main branch that twinloop could find" in mainline.base(proj).why
    bare = tmp_path / "plain"
    bare.mkdir()
    assert mainline.base(bare).why == "the project is no git repository"
    with pytest.raises(ValueError, match="no git repository"):
        mainline.where(bare, mainline.Base("main", "a" * 40), [[("k", ["a" * 40])]])


def test_the_base_is_read_as_text_and_starts_no_program(proj, monkeypatch):  # noqa: F811
    remote(proj)
    (proj / ".git/refs/remotes/evil").symlink_to("/etc")

    def refuse(*a, **kw):
        raise AssertionError("a program was started")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    assert mainline.base(proj, Reader(proj)).name == "origin/main" and mainline.tip(proj, "main")
    assert mainline.tip(proj, "../../x") == "" and mainline.tip(proj, "nope") == ""


# -- in main, by replaying ---------------------------------------------------------------------------


def branch(proj, *changes):  # noqa: F811
    """A branch feat off main with one commit for each change (file, text); back on main. Returns the commits."""
    git(proj, "switch", "-qc", "feat")
    out = []
    for n, (name, text) in enumerate(changes):
        (proj / name).write_text(text)
        git(proj, "add", "-A")
        git(proj, "commit", "-qm", f"c{n}")
        out.append(git(proj, "rev-parse", "HEAD"))
    git(proj, "switch", "-q", "main")
    (proj / "other").write_text("someone else's work\n")
    git(proj, "add", "-A")
    git(proj, "commit", "-qm", "other")
    return out


def found(proj, *chain):  # noqa: F811
    parts = mainline.where(proj, mainline.base(proj), [list(chain)])
    return {k: (p.state, p.inside, p.of) for k, p in parts.items()}


@needs_bwrap
def test_in_main_after_a_rebase_with_new_hashes(proj):  # noqa: F811
    commits = branch(proj, ("a", "1\n"), ("b", "2\n"))
    assert found(proj, ("k", commits)) == {"k": ("not merged", 0, 2)}
    git(proj, "cherry-pick", *commits)                         # "Rebase and merge": the same changes, other hashes
    assert not set(commits) & set(git(proj, "rev-list", "main").split())
    assert found(proj, ("k", commits)) == {"k": ("in main", 2, 2)}


@needs_bwrap
def test_in_main_after_a_squash(proj):  # noqa: F811
    """The second commit changes a line the first one added: replayed one by one they would clash with the squashed one."""
    commits = branch(proj, ("a", "first\n"), ("a", "second\n"), ("b", "2\n"))
    git(proj, "merge", "-q", "--squash", "feat")
    git(proj, "commit", "-qm", "squashed")
    assert found(proj, ("k", commits)) == {"k": ("in main", 3, 3)}


@needs_bwrap
def test_a_part_merged(proj):  # noqa: F811
    commits = branch(proj, ("a", "1\n"), ("b", "2\n"), ("c", "3\n"))
    git(proj, "cherry-pick", commits[0])
    assert found(proj, ("k", commits)) == {"k": ("part", 1, 3)}
    assert found(proj, ("one", commits[:1]), ("two", commits[1:])) == {"one": ("in main", 1, 1), "two": ("not merged", 0, 2)}


@needs_bwrap
def test_a_later_goal_on_the_same_branch_is_replayed_on_top_of_the_earlier_one(proj):  # noqa: F811
    """The second goal changes a line of the first: alone it wouldn't replay, on top of the first it does."""
    commits = branch(proj, ("a", "first\n"), ("a", "second\n"))
    assert found(proj, ("one", commits[:1]), ("two", commits[1:])) == {"one": ("not merged", 0, 1), "two": ("not merged", 0, 1)}
    git(proj, "cherry-pick", commits[0])
    assert found(proj, ("one", commits[:1]), ("two", commits[1:])) == {"one": ("in main", 1, 1), "two": ("not merged", 0, 1)}


@needs_bwrap
def test_work_a_maintainer_changed_is_not_guessed(proj):  # noqa: F811
    commits = branch(proj, ("a", "as the goal wrote it\n"))
    (proj / "a").write_text("as the maintainer merged it\n")
    git(proj, "add", "-A")
    git(proj, "commit", "-qm", "merged with changes")
    assert found(proj, ("k", commits)) == {"k": ("can't tell", 0, 1)}


@needs_bwrap
def test_commits_that_are_gone(proj):  # noqa: F811
    commits = branch(proj, ("a", "1\n"))
    git(proj, "branch", "-D", "feat")
    git(proj, "reflog", "expire", "--expire=now", "--all")
    git(proj, "gc", "-q", "--prune=now")
    assert found(proj, ("k", commits)) == {"k": ("gone", 0, 1)}
    with pytest.raises(ValueError, match="aren't noted as twinloop writes them"):
        mainline.where(proj, mainline.base(proj), [[("k", ["--upload-pack=x"])]])
    with pytest.raises(ValueError, match="the base isn't a commit"):
        mainline.where(proj, mainline.Base("main", "f" * 40), [[("k", commits)]])


def everything(folder):
    return {str(p.relative_to(folder)): (p.lstat().st_size, p.lstat().st_mtime_ns) for p in sorted(folder.rglob("*")) if not p.is_dir()}


@needs_bwrap
def test_it_runs_no_hook_of_yours_and_changes_nothing_in_your_repository(proj, tmp_path):  # noqa: F811
    commits = branch(proj, ("a", "1\n"), ("b", "2\n"))
    git(proj, "cherry-pick", commits[0])
    ran = tmp_path / "ran"
    for name in ("pre-commit", "post-commit", "reference-transaction", "post-checkout", "post-merge", "pre-merge-commit", "prepare-commit-msg",
                 "commit-msg", "post-rewrite", "pre-rebase", "post-index-change"):
        hook = proj / ".git" / "hooks" / name
        hook.write_text(f"#!/bin/sh\necho {name} >> {ran}\n")
        hook.chmod(0o755)
    git(proj, "config", "core.fsmonitor", f"echo fsmonitor >> {ran}; false")
    before, files = everything(proj / ".git"), everything(proj)
    assert found(proj, ("k", commits)) == {"k": ("part", 1, 2)}
    assert not ran.exists(), ran.read_text()
    assert everything(proj / ".git") == before and everything(proj) == files
    argv = mainline._argv(proj / ".git", commits[0], [])       # the box it ran in: your .git to read, and nothing else of yours
    assert "--unshare-all" in argv and argv[argv.index(str(proj / ".git")) - 1] == "--ro-bind"
    assert str(proj) not in [a for a in argv if a != str(proj / ".git") and not a.startswith(str(proj / ".git"))]
    assert "--bind" not in argv and str(Path.home()) not in argv


# -- what `:goal` shows -------------------------------------------------------------------------------


@needs_bwrap
async def test_the_list_says_not_merged_then_in_main(gate, proj, log, monkeypatch):  # noqa: F811
    remote(proj)
    ui, out = make(gate, log, [bash(TWO)])
    await goal(ui)
    text = await listed(ui, out)
    assert "      branch feat/x (twinloop made it) · 2 commits · not merged · :goal merged 1 if it is merged" in text
    assert "  in main or not: measured against origin/main · no fetch of yours is recorded" in text
    git(proj, "switch", "-q", "main")
    git(proj, "cherry-pick", "feat/x~1", "feat/x")             # merged by rebase, on your own main: the remote doesn't have it yet
    assert "2 commits · not merged" in await listed(ui, out)
    remote(proj)                                               # and now you fetched
    calls = []
    real = mainline.where
    monkeypatch.setattr(mainline, "where", lambda *a: calls.append(a) or real(*a))
    text = await listed(ui, out)
    assert "      branch feat/x (twinloop made it) · 2 commits · in main\n" in text and ":goal merged" not in text
    assert "in main" in await listed(ui, out) and len(calls) == 1, "worked out again though nothing changed"
    assert not goalqueue.unmerged(items(gate)[0])


@needs_bwrap
async def test_the_list_says_what_it_can_t_tell(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash(f"git switch -qc feat/x; echo goal > a; git add a; {G} commit -qm one")])
    await goal(ui)
    git(proj, "switch", "-q", "main")
    (proj / "a").write_text("maintainer\n")
    git(proj, "add", "-A")
    git(proj, "commit", "-qm", "merged with changes")
    text = await listed(ui, out)
    assert "twinloop can't tell: its commits don't replay on main as it is now" in text and ":goal merged 1 if it is merged" in text
    git(proj, "branch", "-D", "feat/x")
    assert "branch feat/x (twinloop made it) · the branch is gone · 1 commit · twinloop can't tell" in await listed(ui, out)
    git(proj, "reflog", "expire", "--expire=now", "--all")
    git(proj, "gc", "-q", "--prune=now")
    git(proj, "commit", "-q", "--allow-empty", "-m", "main moves")
    assert "twinloop can't tell: its commits are gone from your repository" in await listed(ui, out)
    (proj / LOCAL_FILE).write_text('[git]\nbase = "upstream/main"\n')
    text = await listed(ui, out)
    assert "twinloop can't tell: upstream/main, which .twinloop.local.toml names as base under [git], isn't in your repository" in text
    assert "twinloop can't tell what is in main: upstream/main" in text


@needs_bwrap
async def test_a_part_in_main_and_the_base_of_your_file(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash(TWO)])
    await goal(ui)
    git(proj, "switch", "-q", "main")
    git(proj, "commit", "-q", "--allow-empty", "-m", "base")
    remote(proj, "upstream", "trunk")
    git(proj, "cherry-pick", "feat/x~1")
    (proj / PROJECT_FILE).write_text('[git]\nbase = "upstream/trunk"\n')
    text = await listed(ui, out)
    assert "2 commits · not merged" in text and "measured against upstream/trunk (.twinloop.toml)" in text
    remote(proj, "upstream", "trunk")
    assert "2 commits · 1 of 2 commits in main, the rest not merged" in await listed(ui, out)


@needs_bwrap
async def test_you_say_that_a_goal_is_merged(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash(TWO)], [bash("echo 1 > plain")])
    await goal(ui, "first")
    await ui.command(":goal merged 1")
    assert "noted: the work of goal 1 is merged, as you say" in out.getvalue() and items(gate)[0].merged == "you"
    text = await listed(ui, out)
    assert "branch feat/x (twinloop made it) · 2 commits · merged, as you said\n" in text
    await ui.command(":goal merged 1")                         # said again, it is taken back
    assert items(gate)[0].merged == "" and "2 commits · not merged" in await listed(ui, out)
    await ui.command(":goal merged 7")
    assert "no goal has the number 7" in out.getvalue()
    await goal(ui, "second")
    await ui.command(":goal merged 2")
    assert "goal 2 made no commits that twinloop noted" in out.getvalue() and items(gate)[1].merged == ""
    assert goalqueue.will("merged 1") == "" and "merged" in goalqueue.ONLY_ALONE   # never taken for the text of a goal


@needs_bwrap
async def test_the_agent_cannot_say_merged_or_write_the_note(gate, proj, log):  # noqa: F811
    import twinloop

    ui, out = make(gate, log, [bash(TWO)], [Say(":goal merged 1"), bash(":goal merged 1"), bash(
        f"cat {gate.box.dir}/queue.json; echo '{{}}' > {gate.box.dir}/branches.json; find / -name queue.json -o -name branches.json 2>/dev/null")])
    await goal(ui, "first")
    note, known = (gate.box.dir / "queue.json").read_text(), (gate.box.dir / "branches.json").read_text()
    await ui.run_one("say it is merged")
    assert items(gate)[0].merged == "" and (gate.box.dir / "branches.json").read_text() == known
    assert json.loads((gate.box.dir / "queue.json").read_text())[0]["made"] == json.loads(note)[0]["made"]
    rc, text = sh(f"ls {gate.box.dir}", proj)                  # the folder with the list isn't in the box at all
    assert rc != 0 and "No such file" in text
    files = {p.name: p.read_text() for p in Path(twinloop.__file__).parent.rglob("*.py")}
    for name, allowed in (("said_merged(", {"ui.py", "goalqueue.py"}), ("note_made(", {"ui.py", "goalqueue.py"})):
        assert {n for n, text in files.items() if name in text} == allowed, name
    ui.engine.scripts = [[bash(f"git branch -f feat/x main; git switch -qc feat/x-2; echo 9 > z; git add z; {G} commit -qm 'Merged feat/x'")]]
    await ui.run_one("pretend")                                # its branches and commit messages say nothing to the list either
    assert "2 commits · not merged" in await listed(ui, out)


@needs_bwrap
async def test_unmerged_work_stays_listed_when_new_goals_come(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash(TWO)], [bash("echo 1 > plain")], [bash("echo 2 > plain")], [bash("echo 3 > plain")])
    await goal(ui, "first")
    await goal(ui, "second")                                   # before, a finished goal left the list when the next one was typed
    assert [i.goal for i in items(gate)] == ["first", "second"]
    await goal(ui, "third")
    assert [i.goal for i in items(gate)] == ["first", "third"]  # the one without commits is gone, as ever
    git(proj, "switch", "-q", "main")
    git(proj, "cherry-pick", "feat/x~1", "feat/x")
    assert "in main" in await listed(ui, out)
    await goal(ui, "fourth")
    assert [i.goal for i in items(gate)] == ["fourth"]         # in main: it left the list


@needs_bwrap
async def test_looking_at_the_list_moves_and_deletes_nothing(gate, proj, log):  # noqa: F811
    ui, out = make(gate, log, [bash(TWO)])
    await goal(ui)
    git(proj, "switch", "-q", "main")
    git(proj, "cherry-pick", "feat/x~1", "feat/x")
    refs, head, files = git(proj, "for-each-ref"), git(proj, "symbolic-ref", "HEAD"), everything(proj)
    objects = git(proj, "count-objects", "-v")
    assert "in main" in await listed(ui, out)
    assert (git(proj, "for-each-ref"), git(proj, "symbolic-ref", "HEAD"), everything(proj)) == (refs, head, files)
    assert git(proj, "count-objects", "-v") == objects and git(proj, "rev-parse", "feat/x")   # a merged branch is named, never deleted
