"""uv run pytest experiments/box_tools   (no network, no Claude)"""

import asyncio
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from box import Box  # noqa: E402
from measure import OWN, decide, options, passes  # noqa: E402
from tasks import SOLUTIONS, TASKS  # noqa: E402


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "project"
    p.mkdir()
    (p / "a.txt").write_text("one\ntwo\ntwo\n")
    return p.resolve()


async def test_file_tools(project):
    async with Box(project) as b:
        assert await b.call("Read", {"file_path": "a.txt"}) == ("1\tone\n2\ttwo\n3\ttwo", False)
        assert await b.call("Read", {"file_path": str(project / "a.txt"), "offset": 2, "limit": 1}) == (
            "2\ttwo\n[lines 2-2 of 3; use offset and limit for the rest]", False)
        text, failed = await b.call("Edit", {"file_path": "a.txt", "old_string": "two", "new_string": "2"})
        assert failed and "2 times" in text
        assert not (await b.call("Edit", {"file_path": "a.txt", "old_string": "two", "new_string": "2", "replace_all": True}))[1]
        assert (project / "a.txt").read_text() == "one\n2\n2\n"
        assert not (await b.call("Write", {"file_path": "new/b.py", "content": "x = 1\r\n"}))[1]
        assert (project / "new/b.py").read_bytes() == b"x = 1\r\n"
        assert "new/b.py" in (await b.call("Glob", {"pattern": "**/*.py"}))[0]
        assert "b.py:1:x = 1" in (await b.call("Grep", {"pattern": "x =", "output_mode": "content"}))[0]
        assert (await b.call("Grep", {"pattern": "--files"}))[0] == "No matches"  # not taken as an option
        for tool, args in (("Read", {"file_path": "no.txt"}), ("Read", {}), ("Nope", {}), ("Bash", {"command": "exit 3"})):
            assert (await b.call(tool, args))[1]


async def test_long_output_says_it_was_cut(project):
    (project / "long.txt").write_text("".join(f"line {i}\n" for i in range(5000)))
    async with Box(project) as b:
        assert "lines 1-2000 of 5000" in (await b.call("Read", {"file_path": "long.txt"}))[0]
        text, _ = await b.call("Bash", {"command": "seq 100000"})
        assert "left out" in text and text.endswith("100000") and len(text) < 31_000


async def test_timeout_and_calls_at_the_same_time(project):
    async with Box(project) as b:
        start = time.perf_counter()
        slow = asyncio.create_task(b.call("Bash", {"command": "sleep 30 & sleep 30", "timeout": 1}))
        await b.call("Read", {"file_path": "a.txt"})
        assert time.perf_counter() - start < 0.9  # didn't wait for the slow one
        text, failed = await slow
        assert failed and "stopped after 1" in text


async def test_nothing_but_the_project_exists(project, tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_KEY", "from-outside")
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET")
    (project / "link").symlink_to(secret)
    (project / "up").symlink_to("..")
    async with Box(project) as b:
        assert (await b.call("Bash", {"command": "ls -A /"}))[0].split() == sorted(
            ["bin", "box", "dev", "etc", "lib", "lib64", "proc", "sbin", str(project).split("/")[1], "usr"])
        assert set((await b.call("Bash", {"command": "ls -A /etc"}))[0].split()) <= {"alternatives", "ld.so.cache"}
        for path in (str(secret), "../secret.txt", "link", "up/secret.txt", "/etc/passwd", f"/proc/1/root{secret}"):
            text, failed = await b.call("Read", {"file_path": path})
            assert failed and "SECRET" not in text, path
        await b.call("Write", {"file_path": "../out.txt", "content": "x"})
        await b.call("Write", {"file_path": "link", "content": "x"})
        await b.call("Bash", {"command": "echo x > ../out2.txt; echo x > /usr/x; echo x >> /box/helper.py"})
        assert secret.read_text() == "SECRET" and not (tmp_path / "out.txt").exists() and not (tmp_path / "out2.txt").exists()
        assert "lo" == (await b.call("Bash", {"command": "ls /sys/class/net 2>/dev/null || tail -n +3 /proc/net/dev | cut -d: -f1 | xargs"}))[0]
        env, _ = await b.call("Bash", {"command": "tr '\\0' '\\n' < /proc/1/environ; env"})
        assert "HOME=/tmp" in env and "from-outside" not in env


async def test_a_command_that_kills_the_helper_ends_the_box_not_us(project):
    async with Box(project) as b:
        assert (await b.call("Bash", {"command": "kill -9 $PPID; sleep 1"})) == ("the box has stopped", True)
        assert (await b.call("Read", {"file_path": "a.txt"})) == ("the box has stopped", True)


def test_only_the_expected_tools_are_offered_and_allowed(project):
    box = options("box", project, Path("/usr/bin/true"), None, {"type": "sdk"})
    assert box.tools == [] and box.allowed_tools == [] and list(box.mcp_servers) == ["box"]
    assert options("own", project, Path("/usr/bin/true"), None, None).mcp_servers == {}
    for name in (*OWN, "WebFetch", "Task", "mcp__other__Read"):
        assert decide("box", project, name, {}) is None
    assert decide("box", project, "mcp__box__Read", {"file_path": "x"}) == {"file_path": "x"}
    for name, inp in (("Read", {"file_path": "/etc/passwd"}), ("Write", {"file_path": "../x"}), ("Glob", {"pattern": "/etc/*"}),
                      ("Glob", {"pattern": "../*"}), ("WebFetch", {})):
        assert decide("own", project, name, inp) is None
    assert decide("own", project, "Bash", {"command": "ls"})["command"].startswith("/usr/bin/bwrap ")


@pytest.mark.parametrize("task", TASKS, ids=lambda t: t.name)
def test_hidden_checks_fail_before_and_pass_after(task, project):
    for name, text in task.files.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text)
    assert not passes(project, task)
    for name, old, new in SOLUTIONS[task.name]:
        text = (project / name).read_text()
        assert old in text
        (project / name).write_text(text.replace(old, new))
    assert passes(project, task)


async def test_speed(project, capsys):
    async with Box(project) as b:
        await b.call("Read", {"file_path": "a.txt"})
        start = time.perf_counter()
        for _ in range(500):
            await b.call("Read", {"file_path": "a.txt"})
        read = (time.perf_counter() - start) * 2
        start = time.perf_counter()
        for _ in range(50):
            await b.call("Bash", {"command": "true"})
        run = (time.perf_counter() - start) * 20
    with capsys.disabled():
        print(f"\nin an open box: Read {read:.2f} ms, an empty command {run:.2f} ms")
