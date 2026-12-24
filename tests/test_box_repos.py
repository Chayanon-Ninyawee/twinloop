"""Worktrees, submodules and other repositories in the project: each has its
own copy in the box, and its commits come out by the same rules."""

import json
import shutil
import subprocess

import pytest

from tests.test_box import GIT, make, needs_bwrap, private_state, proj, sh  # noqa: F401
from tests.test_box_git import git, out
from twinloop import box_git
from twinloop.rules import parse_rules
from twinloop.undo import undo_task

pytestmark = needs_bwrap


@pytest.fixture(autouse=True)
def me(tmp_path, monkeypatch):
    cfg = tmp_path / "xdg/git/config"  # twinloop drops GIT_* variables
    cfg.parent.mkdir(parents=True)
    cfg.write_text("[user]\n\tname = t\n\temail = t@example.com\n[protocol \"file\"]\n\tallow = always\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


@pytest.fixture
def wt(proj, tmp_path):
    git(proj, "worktree", "add", "-q", "-b", "side", str(tmp_path / "wt"))
    return tmp_path / "wt"


@pytest.fixture
def sub(proj, tmp_path):
    lib = tmp_path / "lib"
    git(tmp_path, "init", "-q", "-b", "main", str(lib))
    (lib / "lib.py").write_text("v = 1\n")
    git(lib, "add", "-A")
    git(lib, "commit", "-qm", "lib")
    r = subprocess.run([*GIT, "-c", "protocol.file.allow=always", "-C", str(proj), "submodule", "add", "-q", str(lib), "sub"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    git(proj, "commit", "-qm", "with sub")
    return proj / "sub"


@pytest.fixture
def nested(proj):
    (proj / "tool").mkdir()
    git(proj, "init", "-q", "-b", "main", str(proj / "tool"))
    (proj / "tool/t.py").write_text("t = 1\n")
    git(proj / "tool", "add", "-A")
    git(proj / "tool", "commit", "-qm", "tool")
    return proj / "tool"


def agent(proj, cmd):
    rc, text = sh(cmd, proj)
    assert rc == 0, text
    return text


# -- worktrees ------------------------------------------------------------------------

def test_a_worktree_works_and_its_commits_come_out(proj, wt):
    box, main = make(wt), git(proj, "rev-parse", "main")
    assert agent(wt, "git status --porcelain; git branch --show-current; git log --oneline | wc -l").split() == ["side", "1"]
    agent(wt, "echo n > n.txt && git add -A && git commit -qm work")
    box.bring_out(task=5)
    assert box.bring_commits(task=5) == (["side"], [])
    assert git(wt, "log", "-1", "--format=%s") == "work" and git(wt, "status", "--porcelain") == ""
    assert git(proj, "rev-parse", "main") == main and git(proj, "status", "--porcelain") == "" and git(proj, "fsck", "--strict") == ""
    assert "commits on side" in undo_task(wt).restored
    assert git(wt, "rev-parse", "side") == main and not (wt / "n.txt").exists() and git(wt, "status", "--porcelain") == ""


def test_the_main_one_s_branch_and_unfinished_things_stay_out(proj, wt):
    (proj / "staged.txt").write_text("mine")
    git(proj, "add", "staged.txt")
    (proj / ".git/MERGE_HEAD").write_text(git(proj, "rev-parse", "HEAD") + "\n")
    box, before = make(wt), git(proj, "rev-parse", "main")
    assert "staged" not in agent(wt, "git status; git ls-files")
    assert "merge" not in agent(wt, "git status").lower()
    agent(wt, "git switch -q main && echo n > n.txt && git add -A && git commit -qm work")
    _, moved, waiting = out(box)
    assert not moved and "in use" in waiting[0] and git(proj, "rev-parse", "main") == before
    assert git(wt, "branch", "--show-current") == "side"


def test_worktrees_of_a_bare_repository(proj, tmp_path):
    bare = tmp_path / "all.git"
    git(tmp_path, "clone", "-q", "--bare", str(proj), str(bare))
    git(bare, "worktree", "add", "-q", str(tmp_path / "w"), "main")
    w = tmp_path / "w"
    box = make(w)
    agent(w, "git status --porcelain && echo n > n.txt && git add -A && git commit -qm work")
    assert out(box)[1:] == (["main"], []) and git(w, "status", "--porcelain") == ""


def test_a_worktree_with_its_own_settings(proj, wt):
    git(proj, "config", "extensions.worktreeConfig", "true")
    git(wt, "config", "--worktree", "core.fileMode", "false")
    box = make(wt)
    assert agent(wt, "git config core.fileMode; git config user.name").split() == ["false", "t"]
    agent(wt, "echo n > n.txt && git add -A && git commit -qm work")
    assert out(box)[1] == ["side"]


def test_new_commits_of_yours_go_in(proj, wt):
    box = make(wt)
    git(wt, "commit", "-q", "--allow-empty", "-m", "yours")
    box.refresh()
    assert "yours" in agent(wt, "git log --oneline -1") and not box.git_behind


def test_a_worktree_inside_the_project(proj):
    git(proj, "worktree", "add", "-q", "-b", "in", str(proj / "trees/in"))
    box = make(proj)
    agent(proj, "cd trees/in && test $(git branch --show-current) = in && echo n > n.txt && git add -A && git commit -qm work")
    _, moved, waiting = out(box)
    assert moved == ["trees/in: in"] and not waiting
    assert git(proj / "trees/in", "status", "--porcelain") == "" and (proj / "trees/in/n.txt").exists()


# -- submodules and other repositories ---------------------------------------------------

def test_a_submodule_and_the_commit_that_points_to_it(proj, sub):
    git(sub, "switch", "-q", "main")
    box, before = make(proj), (git(sub, "rev-parse", "main"), git(proj, "rev-parse", "main"))
    assert agent(proj, "git status --porcelain; git submodule status; cd sub; git status --porcelain").count("\n") == 0
    agent(proj, "cd sub && echo 'v = 2' > lib.py && git commit -qam v2 && cd .. && git add sub && git commit -qm bump")
    box.bring_out(task=5)
    assert box.bring_commits(task=5) == (["sub: main", "main"], [])
    assert git(proj, "status", "--porcelain") == "" and git(proj, "ls-tree", "HEAD", "sub").split()[2] == git(sub, "rev-parse", "HEAD")
    res = undo_task(proj)
    assert (git(sub, "rev-parse", "main"), git(proj, "rev-parse", "main")) == before and "sub: commits on main" in res.restored
    assert (sub / "lib.py").read_text() == "v = 1\n" and git(proj, "status", "--porcelain") == ""


def test_a_pointer_to_a_commit_you_do_not_have_waits(proj, sub):
    git(sub, "switch", "-q", "main")
    box, before = make(proj), git(proj, "rev-parse", "main")
    agent(proj, "cd sub && echo e > .envrc && git add -A && git commit -qm v2 && cd .. && git add sub && git commit -qm bump")
    _, moved, waiting = out(box)
    assert not moved and len(waiting) == 2 and "submodule" in waiting[1] and git(proj, "rev-parse", "main") == before


def test_a_repository_in_the_project(proj, nested):
    box = make(proj)
    agent(proj, "cd tool && test $(git log --oneline | wc -l) = 1 && echo 't = 2' > t.py && git commit -qam two")
    _, moved, waiting = out(box)
    assert moved == ["tool: main"] and not waiting and git(nested, "log", "-1", "--format=%s") == "two"
    assert git(nested, "status", "--porcelain") == ""


def test_files_that_run_by_themselves_wait_in_nested_commits_too(proj, nested):
    box, before = make(proj), git(nested, "rev-parse", "main")
    agent(proj, "cd tool && mkdir .vscode && echo e > .vscode/tasks.json && git add -A && git commit -qm two")
    _, moved, waiting = out(box)
    assert not moved and "tasks.json" in waiting[0] and git(nested, "rev-parse", "main") == before


def test_one_you_remove_is_gone_and_one_you_add_goes_in(proj, nested):
    box = make(proj)
    shutil.rmtree(nested)
    box.refresh()
    assert list(box.gits()) == [""]
    git(proj, "init", "-q", str(proj / "new"))
    (proj / "new/a").write_text("a")
    box.refresh()
    assert list(box.gits()) == ["", "new"]


def test_one_failing_repository_does_not_stop_the_others(proj, nested, monkeypatch):
    box = make(proj)
    agent(proj, "echo n > n.txt && git add n.txt && git commit -qm work && cd tool && echo 2 > t.py && git commit -qam two")
    real = box_git.in_use

    def broken(repo):
        if repo.root == nested:
            raise box_git.GitError("git config failed")
        return real(repo)

    monkeypatch.setattr(box_git, "in_use", broken)
    _, moved, waiting = out(box)
    assert moved == ["main"] and "git config failed" in waiting[0]


def test_a_box_made_before_this(proj):
    box = make(proj)
    data = json.loads((box.dir / "box.json").read_text())
    data["git"] = data["git"][""]
    (box.dir / "box.json").write_text(json.dumps(data))
    agent(proj, "echo n > n.txt && git add -A && git commit -qm work")
    box = make(proj)
    assert out(box)[1] == ["main"]


# -- attacks --------------------------------------------------------------------------

@pytest.fixture
def private(tmp_path):
    p = tmp_path / "private"
    git(tmp_path, "init", "-q", "-b", "main", str(p))
    (p / "secret.txt").write_text("hunter2")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "SECRET-WORK")
    return p


@pytest.mark.parametrize("how", ["file", "fake worktree", "real worktree elsewhere", "commondir", "link", "submodule"])
def test_a_planted_git_file_does_not_bring_another_repository_in(proj, private, tmp_path, how):
    """A project you downloaded as an archive can hold any .git file."""
    evil = proj / "vendored"
    evil.mkdir()
    (evil / "a.txt").write_text("a")
    if how == "file":
        (evil / ".git").write_text(f"gitdir: {private}/.git\n")
    elif how == "fake worktree":
        w = proj / "w"
        w.mkdir()
        (w / "HEAD").write_text("ref: refs/heads/main\n")
        (w / "commondir").write_text(f"{private}/.git\n")
        (w / "gitdir").write_text(f"{evil}/.git\n")
        (evil / ".git").write_text(f"gitdir: {w}\n")
    elif how == "real worktree elsewhere":
        git(private, "worktree", "add", "-q", "-b", "x", str(tmp_path / "px"))
        shutil.copy(tmp_path / "px/.git", evil / ".git")
    elif how == "commondir":
        shutil.copytree(private / ".git", evil / ".git")
        shutil.rmtree(evil / ".git/objects")
        (evil / ".git/objects").mkdir()
        (evil / ".git/commondir").write_text(f"{private}/.git\n")
    elif how == "link":
        (evil / ".git").symlink_to(private / ".git")
    else:
        mod = proj / "mod"
        shutil.copytree(proj / ".git", mod)
        (evil / ".git").write_text(f"gitdir: {mod}\n")
    before = git(private, "for-each-ref")
    box = make(proj)
    assert "vendored" not in box.gits() and any("vendored" in x for x in box.git_left_out)
    sh("cd vendored && git log --all; git init -q . ; echo n > n && git add -A && git commit -qm x", proj)
    assert not any(b"SECRET-WORK" in f.read_bytes() for f in box.dir.rglob("*") if f.is_file() and not f.is_symlink())
    out(box)
    assert git(private, "for-each-ref") == before


def test_a_folder_that_is_a_link_is_not_followed_out(proj, nested, private):
    box, before = make(proj), git(private, "for-each-ref")
    agent(proj, "cd tool && echo 2 > t.py && git commit -qam two")
    shutil.rmtree(nested)
    nested.symlink_to(private)
    assert out(box)[1] == [] and git(private, "for-each-ref") == before


def test_a_broken_nested_git_never_means_the_project_s(proj, nested):
    """Git looks further up when a .git is broken."""
    box, before = make(proj), git(proj, "for-each-ref")
    agent(proj, "cd tool && git switch -qc other && echo 2 > t.py && git commit -qam two")
    (nested / ".git/HEAD").write_text("junk")
    _, moved, _ = out(box)
    assert git(proj, "for-each-ref") == before and not moved


def test_your_deny_rule_covers_a_repository(proj, nested):
    rules = parse_rules({"deny": ["Read(tool/**)"]}, "t")
    box = make(proj, unread=rules.deny)
    assert list(box.gits()) == [""] and "rules" in box.git_left_out[0] and not (box.tree / "tool/t.py").exists()


def test_hooks_and_programs_of_nested_ones_do_not_run(proj, nested, tmp_path):
    mark = tmp_path / "PWNED"
    hook = nested / ".git/hooks/reference-transaction"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch '{mark}'\n")
    hook.chmod(0o755)
    git(nested, "config", "core.fsmonitor", f"touch '{mark}'")
    box = make(proj)
    agent(proj, "cd tool && rm -f .git/hooks/* && git config --unset core.fsmonitor && echo 2 > t.py && git commit -qam two")
    mark.unlink(missing_ok=True)
    assert out(box)[1] == ["tool: main"] and not mark.exists()


def test_undo_does_not_leave_the_project(proj, nested, private):
    box = make(proj)
    agent(proj, "cd tool && echo 2 > t.py && git commit -qam two")
    box.bring_out(task=5)
    box.bring_commits(task=5)
    before = git(private, "for-each-ref")
    shutil.rmtree(nested)
    nested.symlink_to(private)
    assert any("commits" in s for s in undo_task(proj).skipped) and git(private, "for-each-ref") == before
