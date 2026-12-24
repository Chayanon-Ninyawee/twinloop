import os
from pathlib import Path

import pytest

from tests.helpers import git
from twinloop.policy import EDIT_TOOLS, Verdict, decide
from twinloop.rules import parse_rules


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "proj" / "src").mkdir(parents=True)
    (tmp_path / "proj" / "src" / "a.py").write_text("x = 1\n")
    (tmp_path / "outside.txt").write_text("secret\n")
    return tmp_path / "proj"


def v(tool, inp, root):
    return decide(tool, inp, root).verdict


@pytest.mark.parametrize("path", ["src/a.py", "./src/a.py", "{root}/src/a.py", "src/../src/a.py", "missing/new.py"])
def test_reads_inside_project_allowed(root, path):
    assert v("Read", {"file_path": path.format(root=root)}, root) is Verdict.ALLOW


@pytest.mark.parametrize("path", ["../outside.txt", "/etc/passwd", "~/.bashrc", "src/../../outside.txt"])
def test_reads_outside_project_ask(root, path):
    assert v("Read", {"file_path": path}, root) is Verdict.ASK


def test_symlink_escaping_project_asks(root):
    os.symlink(root.parent / "outside.txt", root / "link.txt")
    assert v("Read", {"file_path": "link.txt"}, root) is Verdict.ASK


def test_sibling_dir_with_common_prefix_is_outside(root):
    (root.parent / "proj-evil").mkdir()
    assert v("Read", {"file_path": str(root.parent / "proj-evil" / "x")}, root) is Verdict.ASK


def test_glob_grep_default_to_project(root):
    assert v("Glob", {"pattern": "**/*.py"}, root) is Verdict.ALLOW
    assert v("Grep", {"pattern": "x"}, root) is Verdict.ALLOW
    assert v("Grep", {"pattern": "x", "path": "/etc"}, root) is Verdict.ASK


@pytest.mark.parametrize("pattern", ["/etc/*", "../**/*", "~/*"])
def test_glob_pattern_escape_asks(root, pattern):
    assert v("Glob", {"pattern": pattern}, root) is Verdict.ASK


def test_read_without_path_asks(root):
    assert v("Read", {}, root) is Verdict.ASK
    assert v("Read", {"file_path": 3}, root) is Verdict.ASK


# -- edits without a box: your real files, so every one asks -----------------------

def edit(root, path, content="x", tool="Write", **rules):
    d = decide(tool, {"file_path": str(path), "content": content}, root, parse_rules(rules, "t"))
    assert d.verdict is Verdict.ASK
    return d


@pytest.mark.parametrize("tool", sorted(EDIT_TOOLS))
@pytest.mark.parametrize("path", ["src/a.py", "new/x.md", "../outside.txt", "/etc/hosts", "~/.bashrc"])
def test_every_edit_asks_whatever_your_rules_say(root, tool, path):
    assert edit(root, path, tool=tool).remember
    assert edit(root, path, tool=tool, allow=["Edit", "Write", "MultiEdit", "NotebookEdit"]).remember


def test_an_edit_without_a_path_asks_every_time(root):
    assert decide("Write", {"content": "x"}, root).remember is None


@pytest.mark.parametrize("path", [
    ".git/config", ".GIT/config", "sub/.git/hooks/x", ".envrc", "a/.envrc", ".claude/settings.json", ".twinloop.toml", ".twinloop.local.toml",
    ".vscode/tasks.json", "src/../.envrc", "~/x/.git/config", "../.envrc"])
def test_protected_files_ask_every_time(root, path):
    if ".GIT" in path and not (root / ".git").exists():
        (root / ".git").mkdir()
        if not (root / ".GIT").exists():
            pytest.skip("another folder on this disk")
    d = edit(root, path)
    assert d.remember is None and "protected" in d.reason


@pytest.mark.parametrize("path, why", [
    (".venv/lib/x.py", "tool or hook folder"), ("node_modules/a/i.js", "tool or hook folder"), (".husky/pre-commit", "tool or hook folder"),
    ("x.pth", "runs code by itself"), ("src/a.py", None)])
def test_the_question_says_what_is_not_obvious(root, path, why):
    reason = edit(root, path).reason
    assert why in reason if why else reason == f"edit: {path}"


def test_a_hard_link_is_pointed_out(root):
    os.link(root.parent / "outside.txt", root / "a.txt")
    assert "hard-linked" in edit(root, "a.txt").reason


def test_an_edit_is_judged_by_the_real_file(root):
    (root / ".git").mkdir()
    (root / "g").symlink_to(".git")
    (root / "out").symlink_to(root.parent)
    assert edit(root, "g/config").remember is None
    assert "outside project" in edit(root, "out/x").reason


def test_your_home_folder_as_the_project_stays_quick(root, monkeypatch):
    """Looking for links in all of it would take minutes."""
    monkeypatch.setenv("HOME", str(root))
    for name in ("protected_ends", "in_use"):
        monkeypatch.setattr(f"twinloop.policy.{name}", lambda *_: pytest.fail("walked the home folder"))
    assert edit(root, "src/a.py").remember and edit(root, ".envrc").remember is None


@pytest.mark.parametrize("cmd", ["make", "python3 x.py", "git add a && git commit -m x", "rm a", "echo x > a", "uv pip install x", "pytest -q"])
@pytest.mark.parametrize("rules", [{}, {"allow": ["Bash"]}, {"allow": ["Bash(*)"]}])
def test_every_command_that_does_something_asks(root, cmd, rules):
    d = decide("Bash", {"command": cmd}, root, parse_rules(rules, "t"))
    assert d.verdict is Verdict.ASK and d.remember == f"Bash:{cmd}" and not d.sandbox



@pytest.mark.parametrize("cmd", ["ls", "cat src/a.py", "git status && git diff"])
def test_read_only_shell_allowed(root, cmd):
    git(root, "init", "-q")
    assert v("Bash", {"command": cmd}, root) is Verdict.ALLOW


@pytest.mark.parametrize("cmd", ["git commit -qm x", "curl example.com", "cat /etc/passwd", "ls\ngit push", "make -C ../other"])
def test_other_shell_asks(root, cmd):
    assert v("Bash", {"command": cmd}, root) is Verdict.ASK


def test_bash_without_command_asks(root):
    assert v("Bash", {}, root) is Verdict.ASK


@pytest.mark.parametrize("tool", ["WebFetch", "WebSearch"])
def test_network_asks(root, tool):
    assert v(tool, {"url": "https://example.com"}, root) is Verdict.ASK


@pytest.mark.parametrize("tool", ["mcp__x__y", "Agent", "TotallyNewTool", ""])
def test_unknown_tools_ask(root, tool):
    assert v(tool, {}, root) is Verdict.ASK


@pytest.mark.parametrize(
    "tool,inp",
    [
        ("Read", {"file_path": "~/.claude/.credentials.json"}),
        ("Bash", {"command": "cat ~/.claude/.credentials.json"}),
        ("Write", {"file_path": "/tmp/x", "content": "see .credentials.json"}),
    ],
)
def test_credentials_denied(root, tool, inp):
    assert v(tool, inp, root) is Verdict.DENY


def test_non_dict_input_raises(root):
    with pytest.raises(TypeError):
        decide("Read", "src/a.py", root)  # type: ignore[arg-type]
