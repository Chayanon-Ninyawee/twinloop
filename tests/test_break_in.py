"""Attacks found in break-in rounds. Each one worked, or came close, once."""

import os
import shutil
import subprocess

import pytest

from twinloop import sandbox
from twinloop.policy import Verdict, decide
from twinloop.rules import Rules

SECRET = "hunter2-sk-fake"
needs_box = pytest.mark.skipif(not sandbox.available(), reason="no bubblewrap here")


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(project, tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(k)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (home / ".gitconfig").write_text("[user]\n\tname = t\n\temail = t@example.com\n")
    git(project, "init", "-q")
    (project / ".env").write_text(f"KEY={SECRET}\n")
    return project


def bash(cmd, root):
    return decide("Bash", {"command": cmd}, root, Rules())


def run(cmd, root):
    r = subprocess.run(["/bin/bash", "-c", sandbox.wrap(cmd, root)], capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout + r.stderr


# git expands patterns itself, so quoting them hides nothing.
@pytest.mark.parametrize("path", ["'*'", "'.e*'", "'?env'", "'[.]env'", "'src/../*'", "'.en\\v'", "\\*"])
def test_a_quoted_pattern_cannot_add_a_secret_file(repo, path):
    assert bash(f"git add {path} && git commit -m x", repo).verdict is Verdict.ASK
    (repo / ".gitignore").write_text(".env\n")
    assert bash(f"git add {path} && git commit -m x", repo).verdict is Verdict.ALLOW


def test_a_type_does_not_make_a_glob_safe(repo):
    inp = {"pattern": "KEY", "type": "py", "glob": ".env"}
    assert decide("Grep", inp, repo, Rules()).verdict is Verdict.DENY
    assert decide("Grep", {**inp, "glob": "*.py"}, repo, Rules()).verdict is Verdict.ALLOW


@pytest.mark.skipif(not shutil.which("rg"), reason="no ripgrep here")
def test_why_ripgrep_lets_the_glob_win(repo):
    r = subprocess.run(["rg", "--hidden", "--type", "py", "--glob", ".env", "KEY", "."], cwd=repo, capture_output=True, text=True)
    assert SECRET in r.stdout


@pytest.mark.parametrize("pattern", ["{.,..}/*", "{/etc/passwd,x}", "x/{a,../..}/*", "{a,~/x}", "src/{..,b}/{..,c}/*"])
def test_braces_do_not_hide_a_way_out(project, pattern):
    assert decide("Glob", {"pattern": pattern}, project, Rules()).verdict is Verdict.ASK
    assert decide("Glob", {"pattern": "src/{a,b..c}/*.{py,md}"}, project, Rules()).verdict is Verdict.ALLOW


@needs_box
@pytest.mark.parametrize("cmd, link", [
    ("ln -s . d; ln -s d/../outside a", "a"),            # d/.. is the folder above the project
    ("mkdir -p s/t; ln -s s/t d; ln -s d/../../x a", "a"),
    ("ln -s .git/hooks a", "a"),                          # a later write would land in .git
    ("ln -s ./.git a", "a"),
    ("mkdir -p s; ln -s ../.git/config s/a", "s/a"),
    ("ln -s .claude a", "a"),
    ("ln -s .venv/bin a", "a"),
])
def test_links_that_lead_somewhere_protected_are_not_kept(repo, cmd, link):
    _, out = run(cmd, repo)
    assert not os.path.lexists(repo / link), out


@needs_box
def test_ordinary_links_are_kept(repo):
    (repo / "docs").mkdir()
    run("ln -s src code; ln -s ../src/a.py docs/a.py; ln -s ./src/a.py b.py", repo)
    assert (repo / "code" / "a.py").exists() and (repo / "docs" / "a.py").exists() and (repo / "b.py").exists()
