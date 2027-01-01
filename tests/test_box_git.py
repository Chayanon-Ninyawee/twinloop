"""Commits made in the box come out only as checked objects, and only
forward."""

import subprocess

import pytest

from twinloop import box_git
from twinloop.undo import undo_task

from tests.test_box import GIT, make, needs_bwrap, private_state, proj, sh  # noqa: F401

pytestmark = needs_bwrap


def git(proj, *args):
    return subprocess.run([*GIT, "-C", str(proj), *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def box(proj):
    git(proj, "config", "user.name", "Someone \"Q\" \\ x")
    git(proj, "config", "user.email", "s@example.com")
    return make(proj)


def out(box, **kw):
    res = box.bring_out(**kw)
    return res, *box.bring_commits()


def commit(proj, change, msg="work"):
    rc, text = sh(f"{change} && git add -A && git commit -qm {msg}", proj)
    assert rc == 0, text


def test_a_commit_comes_out_with_your_name(proj, box):
    commit(proj, "echo 'x = 2' > src/a.py")
    _, moved, waiting = out(box)
    assert (moved, waiting) == (["main"], [])
    assert git(proj, "log", "-1", "--format=%an|%s") == 'Someone "Q" \\ x|work'
    assert git(proj, "status", "--porcelain") == "" and git(proj, "fsck", "--strict") == ""


def test_a_new_branch_is_followed(proj, box):
    commit(proj, "git switch -qc feature && echo n > n.txt")
    _, moved, waiting = out(box)
    assert moved == ["feature", "now on feature"] and not waiting
    assert git(proj, "branch", "--show-current") == "feature" and git(proj, "status", "--porcelain") == ""


def test_the_next_task_goes_on_from_there(proj, box):
    commit(proj, "echo 1 > one")
    out(box)
    git(proj, "commit", "-q", "--allow-empty", "-m", "yours")
    assert box.refresh() == [] and not box.git_behind
    assert "yours" in sh("git log --oneline -1", proj)[1]
    commit(proj, "echo 2 > two")
    assert out(box)[1] == ["main"] and git(proj, "rev-list", "--count", "HEAD") == "4"


@pytest.mark.parametrize("change", ["echo evil > .envrc", "mkdir -p .vscode && echo evil > .vscode/tasks.json",
                                    "echo x > my.pem"])
def test_a_commit_with_a_waiting_file_waits_too(proj, box, change):
    before = git(proj, "rev-parse", "HEAD")
    commit(proj, change)
    res, moved, waiting = out(box)
    assert res.held and not moved and "waits for your yes" in waiting[0] and git(proj, "rev-parse", "HEAD") == before
    res, moved, waiting = out(box, approved={h.path: h.entry for h in res.held})
    assert moved == ["main"] and not waiting


def test_a_waiting_file_cannot_hide_in_an_earlier_commit(proj, box):
    commit(proj, "echo evil > .envrc")
    commit(proj, "git rm -q .envrc && echo ok > ok.txt")
    res, moved, waiting = out(box)
    assert not res.held and not moved and ".envrc" in waiting[0]


def test_history_you_have_is_not_rewritten(proj, box):
    before = git(proj, "rev-parse", "HEAD")
    assert sh("echo z > z && git add -A && git commit -q --amend -m rewritten", proj)[0] == 0
    _, moved, waiting = out(box)
    assert not moved and "rewrites" in waiting[0] and git(proj, "rev-parse", "HEAD") == before


def test_your_own_new_commit_wins(proj, box):
    commit(proj, "echo a > agent.txt")
    git(proj, "commit", "-q", "--allow-empty", "-m", "yours")
    before = git(proj, "rev-parse", "HEAD")
    _, moved, waiting = out(box)
    assert not moved and "changed this branch too" in waiting[0] and git(proj, "rev-parse", "HEAD") == before
    box.refresh()
    assert box.git_behind and "work" in sh("git log --oneline -1", proj)[1]


def test_your_staged_changes_are_kept(proj, box):
    (proj / "staged.txt").write_text("mine")
    git(proj, "add", "staged.txt")
    commit(proj, "echo a > agent.txt")
    _, moved, waiting = out(box)
    assert not moved and "staged" in waiting[0] and "staged.txt" in git(proj, "diff", "--cached", "--name-only")


def test_a_submodule_waits(proj, box):
    assert sh("git update-index --add --cacheinfo 160000,$(git rev-parse HEAD),sub && git commit -qm sub", proj)[0] == 0
    _, moved, waiting = out(box)
    assert not moved and "submodule" in waiting[0]


def test_broken_objects_do_not_get_in(proj, box):
    commit(proj, "echo a > agent.txt")
    before = git(proj, "rev-parse", "HEAD")
    assert sh("b=$(git rev-parse HEAD:agent.txt); f=.git/objects/${b:0:2}/${b:2}; chmod u+w $f; echo junk > $f", proj)[0] == 0
    _, moved, waiting = out(box)
    assert not moved and waiting and git(proj, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("trick", [
    "echo /etc > .git/objects/info/alternates",
    "rm -rf .git/objects && ln -s /tmp .git/objects",
    "ln -sf /etc/passwd .git/refs/heads/evil",
    "printf 'ref: refs/heads/../../config\\n' > .git/HEAD",
    "echo not-a-commit > .git/refs/heads/evil",
    "mkdir -p '.git/refs/heads/--upload-pack=x' && cp .git/refs/heads/main '.git/refs/heads/--upload-pack=x/y'",
])
def test_a_forged_git_folder_changes_nothing(proj, box, trick):
    before = git(proj, "for-each-ref"), git(proj, "symbolic-ref", "HEAD"), (proj / ".git/config").read_bytes()
    sh(trick, proj)
    _, moved, _ = out(box)
    assert not moved
    assert (git(proj, "for-each-ref"), git(proj, "symbolic-ref", "HEAD"), (proj / ".git/config").read_bytes()) == before


# -- :undo ------------------------------------------------------------------------------

def state(proj):
    return git(proj, "for-each-ref"), git(proj, "symbolic-ref", "HEAD"), git(proj, "status", "--porcelain"), (proj / "src/a.py").read_text()


def test_undo_takes_back_files_and_commits_together(proj, box):
    before = state(proj)
    commit(proj, "echo 'x = 2' > src/a.py")
    commit(proj, "git switch -qc feature && echo n > n.txt")
    box.bring_out(task=5)
    assert box.bring_commits(task=5)[0] == ["feature", "main", "now on feature"]
    res = undo_task(proj)
    assert not res.skipped and "commits on main" in res.restored and "branch feature" in res.restored
    assert state(proj) == before and not (proj / "n.txt").exists()
    assert undo_task(proj).nothing
    # The box follows, and the next work comes out as usual.
    box.refresh()
    assert not box.git_behind and "one" in sh("git log --oneline -1", proj)[1]
    commit(proj, "echo again > again.txt")
    assert out(box)[1] == ["main"]


def test_undo_keeps_what_you_did_since(proj, box):
    commit(proj, "echo 'x = 2' > src/a.py")
    box.bring_out(task=5)
    box.bring_commits(task=5)
    git(proj, "commit", "-q", "--allow-empty", "-m", "yours")
    at = git(proj, "rev-parse", "HEAD")
    res = undo_task(proj)
    assert any("newer" in s for s in res.skipped) and git(proj, "rev-parse", "HEAD") == at


def test_undo_with_staged_changes_leaves_the_branch(proj, box):
    commit(proj, "echo a > agent.txt")
    box.bring_out(task=5)
    box.bring_commits(task=5)
    (proj / "mine.txt").write_text("mine")
    git(proj, "add", "mine.txt")
    at = git(proj, "rev-parse", "HEAD")
    res = undo_task(proj)
    assert any("staged" in s for s in res.skipped) and git(proj, "rev-parse", "HEAD") == at and res.kept
    assert "mine.txt" in git(proj, "diff", "--cached", "--name-only")
    git(proj, "restore", "--staged", "mine.txt")
    assert "commits on main" in undo_task(proj).restored


def test_undo_when_you_are_on_another_branch(proj, box):
    old = git(proj, "rev-parse", "HEAD")
    commit(proj, "echo a > agent.txt")
    box.bring_out(task=5)
    box.bring_commits(task=5)
    git(proj, "switch", "-qc", "yours")
    res = undo_task(proj)
    assert git(proj, "branch", "--show-current") == "yours" and git(proj, "rev-parse", "main") == old
    assert "commits on main" in res.restored


def test_your_hooks_do_not_run_the_agent_s_scripts(proj, box, tmp_path):
    """Your hook calls a script of the project, and the agent changed it."""
    mark = tmp_path / "PWNED"
    for name in ("reference-transaction", "post-index-change", "post-checkout"):
        hook = proj / ".git/hooks" / name
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\nsh '{proj}/run.sh'\n")
        hook.chmod(0o755)
    commit(proj, f"echo \"touch '{mark}'\" > run.sh")
    commit(proj, "git switch -qc feature && echo n > n.txt")
    box.bring_out(task=5)
    assert "main" in box.bring_commits(task=5)[0] and "touch" in (proj / "run.sh").read_text()
    assert not mark.exists()
    assert "commits on main" in undo_task(proj).restored and not mark.exists()


@pytest.mark.parametrize("busy", ["worktree", "rebase"])
def test_a_branch_in_use_elsewhere_is_not_moved(proj, box, tmp_path, busy):
    git(proj, "branch", "other")
    if busy == "worktree":
        git(proj, "worktree", "add", "-q", str(tmp_path / "wt"), "other")
    box, at = make(proj), git(proj, "rev-parse", "other")
    if busy == "rebase":  # you start one while the agent works
        (proj / ".git/rebase-merge").mkdir()
        (proj / ".git/rebase-merge/head-name").write_text("refs/heads/other\n")
    commit(proj, "git switch -q other && echo n > n.txt")
    box.bring_out(task=5)
    moved, waiting = box.bring_commits(task=5)
    assert moved == [] and "in use" in waiting[0] and git(proj, "rev-parse", "other") == at


def test_undo_leaves_a_branch_you_use_in_a_worktree(proj, box, tmp_path):
    commit(proj, "git switch -qc feature && echo n > n.txt")
    commit(proj, "git switch -q main && echo m > m.txt")
    box.bring_out(task=5)
    assert box.bring_commits(task=5)[0] == ["feature", "main"]
    git(proj, "worktree", "add", "-q", str(tmp_path / "wt"), "feature")
    res = undo_task(proj)
    assert "commits on main" in res.restored and any("feature" in s and "in use" in s for s in res.skipped)
    assert git(tmp_path / "wt", "status", "--porcelain") == ""


def test_undo_says_what_it_did_when_git_fails_halfway(proj, box):
    commit(proj, "git switch -qc feature && echo n > n.txt")
    commit(proj, "git switch -q main && echo m > m.txt")
    box.bring_out(task=5)
    box.bring_commits(task=5)
    lock = proj / ".git/refs/heads/feature.lock"
    lock.touch()
    res = undo_task(proj)
    assert "commits on main" in res.restored and any("feature" in s for s in res.skipped)
    assert git(proj, "status", "--porcelain") == ""
    lock.unlink()
    assert "branch feature" in undo_task(proj).restored


def test_a_crash_on_the_way_out_can_still_be_undone(proj, box, monkeypatch):
    at = git(proj, "rev-parse", "main")
    commit(proj, "echo a > agent.txt")
    box.bring_out(task=5)
    real = box_git.git

    def crash(root, *args, **kw):
        if args[0] == "read-tree":
            raise KeyboardInterrupt
        return real(root, *args, **kw)

    monkeypatch.setattr(box_git, "git", crash)
    with pytest.raises(KeyboardInterrupt):
        box.bring_commits(task=5)
    monkeypatch.setattr(box_git, "git", real)
    undo_task(proj)
    assert git(proj, "rev-parse", "main") == at


def test_programs_in_the_box_s_git_config_never_run(proj, box, tmp_path):
    mark = tmp_path / "PWNED"
    sh(f"git config core.fsmonitor 'touch {mark}'; git config core.hooksPath hooks; mkdir hooks; "
       f"printf '#!/bin/sh\\ntouch {mark}\\n' > hooks/reference-transaction; chmod +x hooks/reference-transaction", proj)
    commit(proj, "echo a > agent.txt")
    out(box)
    git(proj, "status")
    assert not mark.exists()


def test_a_box_git_with_no_commit_of_its_own_is_not_stuck(proj):
    """The agent only changed to another branch, which you deleted since (its
    work went into main). No commit of the agent's is left to come out. Then
    your next commit must go in, instead of "the agent has commits of its own
    that didn't come out" for good, with nothing waiting and no command that
    ends it."""
    git(proj, "branch", "side")
    box = make(proj)
    assert sh("git switch -q side", proj)[0] == 0
    git(proj, "branch", "-D", "side")
    _, moved, waiting = out(box)
    assert (moved, waiting) == ([], [])
    git(proj, "commit", "-q", "--allow-empty", "-m", "yours")
    box.refresh()
    assert not box.git_behind and not box.left_behind()
    assert "yours" in sh("git log --oneline -1 main", proj)[1]


def test_a_commit_on_no_branch_still_counts_as_the_agents_own(proj, box):
    """HEAD on no branch, with a commit no branch names: nothing can bring it
    out, so it is still the agent's own work, and the box's git is not replaced
    by yours."""
    assert sh("git switch -q --detach && echo a > agent.txt && git add -A && git commit -qm hanging", proj)[0] == 0
    _, moved, waiting = out(box)
    assert not moved
    git(proj, "commit", "-q", "--allow-empty", "-m", "yours")
    box.refresh()
    assert box.git_behind and "hanging" in sh("git log --oneline -1", proj)[1]
