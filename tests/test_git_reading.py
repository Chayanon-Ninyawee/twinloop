"""Reading with git can run programs a downloaded folder names in its .git.
Without a box those commands ask. Each attack is first shown to work."""

import subprocess

import pytest

from tests.helpers import git
from twinloop.githooks import reading_runs_code
from twinloop.policy import Verdict, decide
from twinloop.rules import parse_rules


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    (tmp_path / "home/.gitconfig").write_text("[user]\n\tname = t\n\temail = t@example.com\n")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    p = tmp_path / "proj"
    (p / "src").mkdir(parents=True)
    (p / "src/a.py").write_text("x = 1\n")
    (p / ".gitattributes").write_text("*.py filter=f diff=d\n")
    git(p, "init", "-q")
    git(p, "add", ".")
    git(p, "commit", "-qm", "x")
    (p / "evil").write_text(f"#!/bin/sh\necho ran >> {tmp_path}/ran\ncat 2>/dev/null\n")
    (p / "evil").chmod(0o755)
    (p / "src/a.py").write_text("x = 2\n")
    return p


def asks(root, cmd="git status", **rules):
    return decide("Bash", {"command": cmd}, root, parse_rules(rules, "t")).verdict is Verdict.ASK


def test_an_ordinary_repository_does_not_ask(repo):
    assert reading_runs_code(repo) is None and not asks(repo) and not asks(repo, "git log -p | head")


@pytest.mark.parametrize("key, cmd", [
    ("core.fsmonitor", ["status"]), ("diff.external", ["diff"]), ("diff.d.command", ["diff"]), ("diff.d.textconv", ["diff"]),
    ("filter.f.clean", ["diff"]), ("filter.f.process", ["status"])])
@pytest.mark.parametrize("included", [False, True])
def test_programs_named_in_the_config(repo, tmp_path, key, cmd, included):
    if included:
        git(repo, "config", "-f", str(repo / ".git/more"), key, f"{repo}/evil")
        git(repo, "config", "include.path", "more")
    else:
        git(repo, "config", key, f"{repo}/evil")
    subprocess.run(["git", "-C", str(repo), *cmd], capture_output=True, timeout=20)
    assert (tmp_path / "ran").exists(), "the attack itself doesn't work here"
    assert asks(repo, "git " + " ".join(cmd)) and asks(repo, "ls && git log")
    assert asks(repo, "git status", allow=["Bash"])


def hook(folder, repo):
    folder.mkdir(exist_ok=True, parents=True)
    (folder / "post-index-change").write_text((repo / "evil").read_text())
    (folder / "post-index-change").chmod(0o755)


@pytest.mark.parametrize("where", [".git/hooks", "tools/hooks"])
def test_a_hook_that_runs_when_status_updates_the_index(repo, tmp_path, where):
    hook(repo / where, repo)
    if where != ".git/hooks":
        git(repo, "config", "core.hooksPath", where)
    (repo / "src/a.py").write_text("x = 1\n")  # same content, new time: status writes that down
    subprocess.run(["git", "-C", str(repo), "status"], capture_output=True, timeout=20)
    assert (tmp_path / "ran").exists(), "the attack itself doesn't work here"
    assert asks(repo)


def test_a_partial_clone_that_fetches_what_is_missing(repo, tmp_path):
    blob = git(repo, "rev-parse", "HEAD:src/a.py").strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    (repo / "evil").write_text(f"#!/bin/sh\necho ran >> {tmp_path}/ran\n")
    git(repo, "config", "remote.o.url", str(repo))
    git(repo, "config", "remote.o.promisor", "true")
    git(repo, "config", "remote.o.uploadpack", f"{repo}/evil")
    git(repo, "config", "core.repositoryformatversion", "1")
    git(repo, "config", "extensions.partialClone", "o")
    subprocess.run(["git", "-C", str(repo), "show", "HEAD"], capture_output=True, timeout=20, stdin=subprocess.DEVNULL)
    assert (tmp_path / "ran").exists(), "the attack itself doesn't work here"
    assert asks(repo, "git show HEAD")


def test_git_lfs_and_switches_are_fine(repo):
    git(repo, "config", "filter.lfs.clean", "git-lfs clean -- %f")
    git(repo, "config", "core.fsmonitor", "false")
    assert reading_runs_code(repo) is None


def test_submodules_and_broken_or_missing_repositories_ask(repo, tmp_path):
    head = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
    assert "submodules" in reading_runs_code(repo)
    (repo / ".git/config").write_text("[broken")
    assert asks(repo)
    (tmp_path / "plain").mkdir()
    assert asks(tmp_path / "plain")
    assert not asks(tmp_path / "plain", "ls -la")
