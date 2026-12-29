"""The tests a pull request runs on GitHub (.github/workflows/test.yml,
scripts/ci-test.sh) and the list both read (tests/ci-files.txt): what each
test file needs to run. No test file may be forgotten there, the script runs
the files that need nothing and only names files, and the workflow has no
secret and no right to write."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "tests" / "ci-files.txt"
SCRIPT = ROOT / "scripts" / "ci-test.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "test.yml"

RUN = "nothing"
LEFT_OUT = ("bubblewrap", "browser", "sway", "qemu", "terminal")


def entries(text: str | None = None) -> list[tuple[str, str, str]]:
    """(file, what it needs, the reason) for each line of the list."""
    lines = (LIST.read_text() if text is None else text).splitlines()
    return [tuple((line.split(None, 2) + ["", ""])[:3]) for line in lines if line.strip() and not line.startswith("#")]


def test_files() -> set[str]:
    return {str(p.relative_to(ROOT / "tests")) for p in (ROOT / "tests").rglob("test_*.py")}


test_files.__test__ = False  # a helper, not a test


def problems(listed: list[tuple[str, str, str]], there: set[str]) -> list[str]:
    """What is wrong with the list, in words; nothing if all is well."""
    wrong, names = [], [name for name, _, _ in listed]
    for name in sorted(there - set(names)):
        wrong.append(f"{name} is not in tests/ci-files.txt: say there what it needs to run")
    for name in sorted(set(names) - there):
        wrong.append(f"{name} is in tests/ci-files.txt, but there is no such test file")
    for name in sorted({n for n in names if names.count(n) > 1}):
        wrong.append(f"{name} is in tests/ci-files.txt more than once")
    for name, need, reason in listed:
        if need == RUN and reason:
            wrong.append(f"{name} needs nothing, so it gets no reason: {reason!r}")
        elif need != RUN and need not in LEFT_OUT:
            wrong.append(f"{name}: {need!r} is none of {', '.join((RUN, *LEFT_OUT))}")
        elif need != RUN and len(reason.split()) < 4:
            wrong.append(f"{name} is left out without a reason")
    return wrong


def test_every_test_file_is_run_by_the_job_or_left_out_with_a_reason():
    assert problems(entries(), test_files()) == []
    assert len(test_files()) > 100 and "test_ci_tests.py" in test_files() and "test_box.py" in test_files()


def test_a_forgotten_file_and_a_missing_reason_are_told():
    text = ("# a comment\n\ntest_a.py   nothing\ntest_b.py   bubblewrap  all its tests build a box\ntest_c.py   qemu\n"
            "test_d.py   docker      it starts a container\ntest_gone.py nothing\ntest_a.py   nothing\ntest_e.py nothing because it is small\n")
    assert entries(text)[:3] == [("test_a.py", "nothing", ""), ("test_b.py", "bubblewrap", "all its tests build a box"), ("test_c.py", "qemu", "")]
    said = problems(entries(text), {"test_a.py", "test_b.py", "test_c.py", "test_d.py", "test_e.py", "test_new.py", "sub/test_deep.py"})
    assert said == ["sub/test_deep.py is not in tests/ci-files.txt: say there what it needs to run",
                    "test_new.py is not in tests/ci-files.txt: say there what it needs to run",
                    "test_gone.py is in tests/ci-files.txt, but there is no such test file",
                    "test_a.py is in tests/ci-files.txt more than once",
                    "test_c.py is left out without a reason",
                    "test_d.py: 'docker' is none of nothing, bubblewrap, browser, sway, qemu, terminal",
                    "test_e.py needs nothing, so it gets no reason: 'because it is small'"]
    assert problems(entries("test_a.py nothing\ntest_b.py sway it starts sway in a box\n"), {"test_a.py", "test_b.py"}) == []


def test_the_script_runs_the_files_that_need_nothing_and_no_other():
    r = subprocess.run(["sh", str(SCRIPT), "--list"], capture_output=True, text=True, timeout=30, cwd="/")
    assert r.returncode == 0 and r.stderr == ""
    run = {name for name, need, _ in entries() if need == RUN}
    assert r.stdout.split() == [f"tests/{name}" for name, need, _ in entries() if need == RUN] and len(run) >= 30
    assert "test_ci_tests.py" in run and "test_release.py" in run and "test_bashsafe.py" in run
    assert not run & {"test_box.py", "test_browser.py", "test_screen.py", "test_vm.py", "test_busy_terminal.py"}


def test_the_browser_screen_and_vm_tests_are_left_out_and_not_skipped():
    needs = {name: need for name, need, _ in entries()}
    assert (needs["test_browser.py"], needs["test_screen.py"], needs["test_vm.py"]) == ("browser", "sway", "qemu")
    for name in ("test_browser.py", "test_screen.py", "test_vm.py"):  # the rule that they never skip stays
        text = (ROOT / "tests" / name).read_text()
        assert "skipif" not in text and "pytest.skip" not in text and "importorskip" not in text, name


def test_the_script_only_names_files_and_makes_no_test_skip():
    code = "\n".join(line for line in SCRIPT.read_text().splitlines() if not line.lstrip().startswith("#"))
    assert "exec uv run pytest -q -rs $files\n" in code + "\n" and code.count("pytest") == 1
    for word in ("-k", "-m", "--deselect", "--ignore", "-p ", "-x", "--maxfail", "skip", "xfail", "PYTEST_ADDOPTS", "$@", "$*", "|| true", "TWINLOOP_"):
        assert word not in code, word
    for extra in (["-k", "nothing"], ["--list", "-k", "x"], ["--deselect", "tests/test_auth.py"], ["tests/test_auth.py"]):
        r = subprocess.run(["sh", str(SCRIPT), *extra], capture_output=True, text=True, timeout=30)
        assert r.returncode == 2 and r.stdout == "" and r.stderr == "ci-test.sh takes nothing but --list\n", extra


def test_a_file_the_job_runs_skips_no_test_for_a_missing_program():
    """Without bubblewrap such a test would be skipped in the job, and nobody
    would see that it checks less than it says."""
    for name, need, _ in entries():
        if need != RUN:
            continue
        text = (ROOT / "tests" / name).read_text()
        for word in ("sandbox.available()", "needs_bwrap", "needs_box", "bwrap_path()", "import tests.test_busy_terminal", "from tests.test_busy_terminal"):
            assert name == "test_ci_tests.py" or word not in text, f"{name}: {word}"


def test_the_script_gets_uv_the_way_the_release_job_does():
    get = "if ! command -v uv >/dev/null 2>&1; then\n    curl -LsSf https://astral.sh/uv/install.sh | sh\n    PATH=\"$HOME/.local/bin:$PATH\"\n    export PATH\nfi\n"
    assert get in SCRIPT.read_text() and get in (ROOT / "scripts" / "ci-release.sh").read_text()
    assert SCRIPT.read_text().startswith("#!/bin/sh\n") and "set -eu\n" in SCRIPT.read_text()


def test_the_workflow_runs_the_script_for_pull_requests_and_pushes_to_main():
    text = WORKFLOW.read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")) + "\n"
    assert "on:\n  pull_request:\n    branches: [main]\n  push:\n    branches: [main]\n" in code
    assert "      - run: sh scripts/ci-test.sh\n" in code and code.count("run:") == 1
    assert "runs-on: ubuntu-latest\n" in code and re.search(r"^    timeout-minutes: \d+$", code, re.M)
    assert re.findall(r"uses: (\S+)", code) == ["actions/checkout@v4"]


def test_the_workflow_has_no_secret_and_no_right_to_write():
    """A pull request from a fork runs its own code in this job."""
    text = WORKFLOW.read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")) + "\n"
    assert code.count("permissions:") == 1 and "\npermissions:\n  contents: read\njobs:\n" in code
    assert "persist-credentials: false" in code
    for word in ("pull_request_target", "workflow_run", "secrets", "github.token", "GITHUB_TOKEN", "write", "id-token", "env:", "apt", "sudo"):
        assert word not in code, word
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "pull_request" not in release.replace("pull-requests: write", "")  # the job that may write never runs a stranger's code


@pytest.mark.parametrize("name, words", [
    ("docs/manual/development.md", ("scripts/ci-test.sh", "tests/ci-files.txt", "Require status checks to pass", "not run on GitHub")),
    ("docs/architecture.md", ("tests/test_ci_tests.py", "tests/ci-files.txt", "scripts/ci-test.sh")),
])
def test_the_manual_and_the_architecture_tell_of_it(name, words):
    text = (ROOT / name).read_text()
    for word in words:
        assert word in text, word
