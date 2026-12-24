"""--no-box with your home folder (or /) as the project: "inside the project" is
then nearly everything you have."""

import dataclasses
import json
import subprocess
import sys

import pytest

from tests.helpers import check, git
from tests.test_box import needs_bwrap
from twinloop.gate import PermissionGate
from twinloop.memory_lint import lint_rules
from twinloop.policy import Verdict, decide
from twinloop.risk import assess
from twinloop.rules import Rules, parse_rules

PRIVATE = [".bash_history", ".bashrc", ".npmrc", ".ssh/work", ".ssh/config", ".gnupg/pubring.kbx", ".aws/config", ".kube/config",
           ".docker/config.json", ".config/gh/hosts.yml", ".mozilla/firefox/p/cookies.sqlite", ".local/share/keyrings/login",
           ".local/state/twinloop/logs/x.jsonl", ".config/twinloop/config.toml"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    monkeypatch.setenv("HOME", str(h))
    for rel in [*PRIVATE, "notes.txt", "work/a.py", "work/.hidden"]:
        (h / rel).parent.mkdir(parents=True, exist_ok=True)
        (h / rel).write_text("x\n")
    (h / "work/link").symlink_to(h / ".bash_history")
    (h / "work/dirlink").symlink_to(h / ".config")
    return h


def verdict(tool, inp, root, rules=None):
    return decide(tool, inp, root, rules or Rules()).verdict


@pytest.mark.parametrize("rel", [*PRIVATE, "work/link", "work/dirlink/gh/hosts.yml", "work/../.bashrc"])
@pytest.mark.parametrize("above", [False, True])
def test_your_settings_and_history_ask(home, rel, above):
    root = home.parent if above else home
    assert verdict("Read", {"file_path": str(home / rel)}, root) is Verdict.ASK
    pre = "home/" if above else ""
    for cmd in (f"cat {pre}{rel}", f"ls && head -n1 {pre}{rel}", f"grep -n x {pre}{rel}", f"diff {pre}{rel} {pre}notes.txt"):
        assert verdict("Bash", {"command": cmd}, root) is Verdict.ASK, cmd


@pytest.mark.parametrize("folder", [".", ".config", ".ssh", "work/dirlink", ".config/gh"])
def test_searches_there_do_not_run(home, folder):
    assert verdict("Grep", {"pattern": "x", "path": folder}, home) is Verdict.DENY
    assert verdict("Grep", {"pattern": "x", "path": folder, "glob": "*.yml"}, home) is Verdict.DENY
    assert verdict("Bash", {"command": f"grep -rn x {folder}"}, home) is Verdict.ASK
    assert verdict("Bash", {"command": f"rg x {folder}"}, home) is Verdict.ASK


def test_ordinary_files_do_not_ask(home):
    for rel in ("notes.txt", "work/a.py", "work/.hidden"):
        assert verdict("Read", {"file_path": str(home / rel)}, home) is Verdict.ALLOW
        assert verdict("Bash", {"command": f"cat {rel}"}, home) is Verdict.ALLOW
    assert verdict("Grep", {"pattern": "x", "path": "work"}, home) is Verdict.ALLOW
    assert verdict("Glob", {"pattern": "*.yml", "path": ".config"}, home) is Verdict.ALLOW  # names only
    assert verdict("Bash", {"command": "ls -la .config"}, home) is Verdict.ALLOW


def test_a_project_in_your_home_is_as_before(home):
    root = home / ".config" / "gh"
    assert verdict("Read", {"file_path": "hosts.yml"}, root) is Verdict.ALLOW
    assert verdict("Read", {"file_path": str(home / ".bashrc")}, root) is Verdict.ASK


def test_memory_and_long_results_still_open(home):
    note = home / ".local/share/twinloop/memory/index.md"
    note.parent.mkdir(parents=True)
    note.write_text("- x\n")
    long = home / ".claude/projects/p/s/tool-results/1.txt"
    long.parent.mkdir(parents=True)
    long.write_text("x")
    rules = Rules(memory=(str(note.parent),), results=str(long.parent))
    assert verdict("Read", {"file_path": str(note)}, home, rules) is Verdict.ALLOW
    assert verdict("Read", {"file_path": str(long)}, home, rules) is Verdict.ALLOW


@pytest.mark.parametrize("path", ["/proc/self/environ", "/proc/1/cmdline", "/root/.bashrc", "/var/log/messages", "/run/some.socket"])
def test_the_whole_computer_as_the_project(path):
    from pathlib import Path

    assert verdict("Read", {"file_path": path}, Path("/")) is Verdict.ASK
    assert verdict("Bash", {"command": f"cat {path}"}, Path("/")) is Verdict.ASK


@pytest.mark.parametrize("rel, level, words", [
    (".bashrc", "medium", "your own settings"), (".config/git/config", "medium", "your own settings"),
    (".local/bin/git", "medium", "run by name"), (".config/twinloop/config.toml", "high", "twinloop itself"),
    (".ssh/authorized_keys", "high", "GRANTS ACCESS"), ("notes.txt", "low", "writes")])
def test_the_question_says_what_the_file_is(home, rel, level, words):
    calls = [("Write", {"file_path": str(home / rel), "content": "x"}), ("Bash", {"command": f"echo x >> ~/{rel}"}),
             ("Bash", {"command": f"cp notes.txt ~/{rel}"}), ("Bash", {"command": f"tee {rel}"})]
    for tool, inp in calls[:2] if level == "low" else calls:
        risk = assess(tool, inp, home)
        assert risk.level == level and words in str(risk.ranked()), (inp, risk.ranked())
        assert verdict(tool, inp, home) is Verdict.ASK


@pytest.mark.parametrize("box", [False, pytest.param(True, marks=needs_bwrap)])
async def test_the_memory_cleanup_only_reads_and_writes_notes(home, monkeypatch, box):
    """Its gate asks nobody, with a box and without."""
    monkeypatch.setenv("XDG_STATE_HOME", str(home.parent / "state"))
    project = home / "work" if box else home
    notes = project / ".twinloop/memory"
    notes.mkdir(parents=True)
    main = PermissionGate(project, rules=parse_rules({"allow": ["Bash", "Edit"]}, "t"), box=box)
    await main.fill_box()
    gate = main.for_notes(dataclasses.replace(lint_rules(main.rules), memory=(str(notes),)), max_steps=60)
    try:
        for tool, inp in (("Bash", {"command": "ls"}), ("Write", {"file_path": "a.py", "content": "x"}),
                          ("WebFetch", {"url": "https://docs.python.org/3/"}), ("WebSearch", {"query": "x"}),
                          ("Write", {"file_path": str(notes / "../x.md"), "content": "x"}), ("Task", {})):
            res, asked = await check(gate, tool, inp, yes=True)
            assert not res.allowed and asked is None, (tool, inp)
        res, asked = await check(gate, "Write", {"file_path": str(notes / "pages/a.md"), "content": "- x\n"})
        assert res.allowed and asked is None
        if not box:
            assert not (await check(gate, "Read", {"file_path": str(home / ".bash_history")}))[0].allowed
    finally:
        if main.shop is not None:
            await main.shop.close()


def start(home, *args,stdin="go\n"):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    return subprocess.run([sys.executable, "-m", "twinloop.cli", "-C", str(home), "--engine", "fake", *args],
                          input=stdin, env=env, capture_output=True, text=True, timeout=30)


def test_from_start_to_end(home):
    git(home, "init", "-q")
    (home / ".config/twinloop/config.toml").write_text("")
    refused = start(home)
    assert refused.returncode == 2 and "--no-box" in refused.stderr and "Traceback" not in refused.stderr
    r = start(home, "--no-box", stdin="go\nn\n")
    assert "NO BOX" in r.stdout and "needs approval" in r.stdout and "Traceback" not in r.stderr, r.stderr
    logs = sorted((home / ".local/state/twinloop/logs").glob("2*.jsonl"))
    kinds = [json.loads(line)["kind"] if "kind" in json.loads(line) else "" for line in logs[-1].read_text().splitlines()]
    assert kinds
