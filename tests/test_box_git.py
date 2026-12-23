"""Commits made in the box come out only as checked objects, and only
forward."""

import subprocess

import pytest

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


def test_programs_in_the_box_s_git_config_never_run(proj, box, tmp_path):
    mark = tmp_path / "PWNED"
    sh(f"git config core.fsmonitor 'touch {mark}'; git config core.hooksPath hooks; mkdir hooks; "
       f"printf '#!/bin/sh\\ntouch {mark}\\n' > hooks/reference-transaction; chmod +x hooks/reference-transaction", proj)
    commit(proj, "echo a > agent.txt")
    out(box)
    git(proj, "status")
    assert not mark.exists()
