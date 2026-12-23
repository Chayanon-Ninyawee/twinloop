import os
from pathlib import Path

import pytest

from twinloop.policy import Verdict, decide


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


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit", "NotebookEdit"])
def test_all_edits_ask_even_inside_project(root, tool):
    assert v(tool, {"file_path": "src/a.py"}, root) is Verdict.ASK


@pytest.mark.parametrize("cmd", ["ls", "cat src/a.py", "git status && git diff"])
def test_read_only_shell_allowed(root, cmd):
    assert v("Bash", {"command": cmd}, root) is Verdict.ALLOW


@pytest.mark.parametrize("cmd", ["git commit -qm x", "curl example.com", "cat /etc/passwd", "ls\ngit push", "rm -rf src", "make -C ../other"])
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
