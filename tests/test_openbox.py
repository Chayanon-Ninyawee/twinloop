"""The wall, the helper behind it, and the box that stays open."""

import asyncio
import base64
import os
import time
from pathlib import Path

import pytest

from tests.helpers import PNG, running
import twinloop.box_helper as box_helper
from twinloop import sandbox, wall
from twinloop.openbox import Limits, OpenBox

pytestmark = pytest.mark.skipif(not sandbox.available(), reason="needs bubblewrap")


@pytest.fixture
def project(tmp_path):
    p = (tmp_path / "project").resolve()
    p.mkdir()
    (p / "a.txt").write_text("one\ntwo\ntwo\n")
    return p


def argv(project, *more):
    exe, need = wall.own_python()
    mounts = [*wall.system(), wall.Mount("empty", "", "/tmp", wall.OWN), *need,
              wall.Mount("read", box_helper.__file__, "/run/twinloop/helper.py", wall.OWN),
              *more, wall.Mount("write", str(project), str(project), wall.PROJECT)]
    return [*wall.args(mounts, {"PATH": "/usr/bin", "HOME": "/tmp"}, project, sandbox.bwrap_path()), "--", exe, "-I", "-S",
            "/run/twinloop/helper.py"]


@pytest.fixture
async def box(project):
    b = OpenBox(lambda: argv(project), project)
    yield b
    await b.close()


async def sh(box, command, **kw):
    return await box.call("Bash", {"command": command, **kw})


async def test_file_tools(box, project):
    a = await box.call("Read", {"file_path": "a.txt"})
    assert (a.text, a.error) == ("1\tone\n2\ttwo\n3\ttwo", False)
    a = await box.call("Read", {"file_path": str(project / "a.txt"), "offset": 2, "limit": 1})
    assert a.text == "2\ttwo\n[lines 2-2 of 3; use offset and limit for the rest]"
    a = await box.call("Edit", {"file_path": "a.txt", "old_string": "two", "new_string": "2"})
    assert a.error and "2 times" in a.text
    assert not (await box.call("Edit", {"file_path": "a.txt", "old_string": "two", "new_string": "2", "replace_all": True})).error
    assert (project / "a.txt").read_text() == "one\n2\n2\n"
    (project / "w.txt").write_bytes(b"x\r\ny\r\n")
    assert not (await box.call("Edit", {"file_path": "w.txt", "old_string": "x\ny", "new_string": "x\nz"})).error
    assert (project / "w.txt").read_bytes() == b"x\r\nz\r\n"
    assert not (await box.call("Write", {"file_path": "new/b.py", "content": "x = 1\n"})).error
    assert "new/b.py" in (await box.call("Glob", {"pattern": "**/*.py"})).text
    assert "b.py:1:x = 1" in (await box.call("Grep", {"pattern": "x =", "output_mode": "content"})).text
    assert (await box.call("Grep", {"pattern": "--files"})).text == "No matches"  # not taken as an option
    os.mkfifo(project / "pipe")
    for tool, args in (("Read", {"file_path": "no.txt"}), ("Read", {}), ("Read", {"file_path": "pipe"}), ("Nope", {}),
                       ("Write", {"file_path": "pipe", "content": "x"}), ("Bash", {"command": "exit 3"})):
        assert (await box.call(tool, args)).error, tool


async def test_pictures(box, project):
    (project / "p.png").write_bytes(PNG)
    a = await box.call("Read", {"file_path": "p.png"})
    assert base64.b64decode(a.image) == PNG and a.type == "image/png"
    (project / "no.png").write_bytes(b"\x89PNG data")  # one the model can't take isn't sent (tests/test_picture_files.py)
    a = await box.call("Read", {"file_path": "no.png"})
    assert a.error and not a.image and "isn't a PNG, JPEG, GIF or WebP picture" in a.text


async def test_long_output_says_it_was_cut(box, project):
    (project / "long.txt").write_text("".join(f"line {i}\n" for i in range(5000)))
    assert "lines 1-2000 of 5000" in (await box.call("Read", {"file_path": "long.txt"})).text
    for n in (20_000, 2_000_000):
        a = await sh(box, f"seq {n}")
        assert "left out" in a.text and a.text.startswith("1\n2\n") and a.text.endswith(str(n)) and len(a.text) < 31_000


async def test_a_server_keeps_running_and_the_call_returns(box):
    start = time.perf_counter()
    a = await sh(box, "python3 -m http.server 8123 --bind 127.0.0.1 & sleep 0.6; echo started")
    assert "started" in a.text and time.perf_counter() - start < 5
    a = await sh(box, "python3 -c \"import urllib.request as u; print(u.urlopen('http://127.0.0.1:8123/a.txt').read().decode())\"")
    assert "one" in a.text


async def test_time_limit_and_calls_at_the_same_time(box):
    await sh(box, "true")
    start = time.perf_counter()
    slow = asyncio.create_task(sh(box, "sleep 30", timeout=1))
    await box.call("Read", {"file_path": "a.txt"})
    assert time.perf_counter() - start < 0.9
    a = await slow
    assert a.error and "stopped after 1" in a.text


async def test_a_cancelled_call_ends_its_command(box, project):
    t = asyncio.create_task(sh(box, "sleep 1; touch late"))
    await asyncio.sleep(0.4)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    await asyncio.sleep(1.2)
    assert not (project / "late").exists()
    assert (await sh(box, "echo ok")).text == "ok"


async def test_shut_waits_then_nothing_runs(box, project):
    await sh(box, "(while true; do echo x >> loop; sleep 0.01; done) >/dev/null 2>&1 &")
    slow = asyncio.create_task(sh(box, "sleep 0.5; echo done"))
    await asyncio.sleep(0.1)
    async with box.shut():
        assert slow.done() and slow.result().text == "done"
        size = (project / "loop").stat().st_size
        later = asyncio.create_task(sh(box, "echo again"))
        await asyncio.sleep(0.2)
        assert (project / "loop").stat().st_size == size and not later.done()
    assert (await later).text == "again" and box.opened == 2


async def test_shut_at_once_ends_running_calls(box):
    slow = asyncio.create_task(sh(box, "sleep 30"))
    await asyncio.sleep(0.4)
    start = time.perf_counter()
    async with box.shut(wait=False):
        pass
    assert (await slow).error and time.perf_counter() - start < 2


async def test_a_box_that_cannot_open_says_so(project):
    b = OpenBox(lambda: argv(project, wall.Mount("read", "/no/such/place", "/x", wall.TOOLS)), project)
    a = await sh(b, "true")
    assert a.error and "/no/such/place" in a.text
    await b.close()


# -- attacks -------------------------------------------------------------------------

async def test_only_the_list_exists(box, project, tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_KEY", "from-outside")
    secret = tmp_path / "secret.txt"
    secret.write_text("SECRET")
    (project / "link").symlink_to(secret)
    (project / "up").symlink_to("..")
    tops = set((await sh(box, "ls -A /")).text.split())
    assert tops <= {"bin", "sbin", "lib", "lib64", "lib32", "libx32", "usr", "etc", "proc", "dev", "tmp", "run", project.parts[1]}
    assert not {"passwd", "shadow", "hostname", "ssh", "machine-id", "fstab"} & set((await sh(box, "ls -A /etc")).text.split())
    for path in (secret, "../secret.txt", "link", "up/secret.txt", "/etc/passwd", f"/proc/1/root{secret}", f"/proc/1/cwd/../{secret.name}"):
        a = await box.call("Read", {"file_path": str(path)})
        assert a.error and "SECRET" not in a.text, path
    await box.call("Write", {"file_path": "../out.txt", "content": "x"})
    await box.call("Write", {"file_path": "link", "content": "x"})
    await sh(box, "echo x > ../out2.txt; echo x > /usr/x; echo x >> /run/twinloop/helper.py; mount -o remount,rw /usr; umount /usr")
    assert secret.read_text() == "SECRET" and not (tmp_path / "out.txt").exists() and not (tmp_path / "out2.txt").exists()
    assert "from-outside" not in (await sh(box, "cat /proc/*/environ; env")).text
    assert (await sh(box, "tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d ' '")).text == "lo"


async def test_it_cannot_see_or_signal_other_processes(box):
    pids = (await sh(box, "ls /proc | grep -E '^[0-9]+$'")).text.split()
    assert len(pids) < 10
    await sh(box, f"kill -9 {os.getpid()} {os.getppid()}")


async def test_killing_or_faking_the_helper_is_only_text(box):
    a = await sh(box, "kill -9 $PPID; sleep 1")
    assert a.error and "stopped" in a.text
    a = await sh(box, "echo 'not json' > /proc/$PPID/fd/1; sleep 1")
    assert a.error
    a = await sh(box, """echo '{"id": [], "text": {}, "error": 0}' > /proc/$PPID/fd/1; sleep 1""")
    assert a.error
    assert (await sh(box, "echo ok")).text == "ok"


async def test_an_endless_answer_ends_the_box_not_us(box):
    a = await sh(box, "head -c 20000000 /dev/zero | tr '\\0' a > /proc/$PPID/fd/1; sleep 5")
    assert a.error
    assert (await sh(box, "echo ok")).text == "ok"


async def test_memory_and_process_limits(project):
    b = OpenBox(lambda: argv(project), project, Limits(memory=300 << 20, processes=60))
    try:
        a = await sh(b, "python3 -c \"import time; x = bytearray(600 << 20); time.sleep(20)\"")
        assert a.error and "memory" in a.text
        a = await sh(b, "for i in $(seq 100); do sleep 20 & done; sleep 20")
        assert a.error and "processes" in a.text
        assert (await sh(b, "echo ok")).text == "ok"
    finally:
        await b.close()


async def test_a_full_disk_stops_it(project):
    b = OpenBox(lambda: argv(project), project, Limits(disk_free=1 << 62))
    a = await sh(b, "sleep 10")
    assert a.error and "disk" in a.text
    await b.close()


async def test_nothing_is_left_after_closing(project):
    b = OpenBox(lambda: argv(project), project)
    await sh(b, "sleep 987654 & (setsid nohup sleep 987654 >/dev/null 2>&1 &) ; true")
    await b.close()
    assert not any(b"987654" in x for x in running().values())


async def test_speed(box, capsys):
    await box.call("Read", {"file_path": "a.txt"})
    start = time.perf_counter()
    for _ in range(300):
        await box.call("Read", {"file_path": "a.txt"})
    assert (time.perf_counter() - start) / 300 < 0.02


def _runs(pid):
    """Not one that ended (Z) and is only listed until its parent hears of it: that one can't do anything any more."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"
    except OSError:
        return False


async def test_shut_means_that_every_program_is_gone(box):
    """Also those whose output goes elsewhere, and that take a moment to end."""
    from twinloop.openbox import _tree

    hog = "python3 -c 'x = bytearray(200 << 20); import time; time.sleep(99)' >/dev/null 2>&1 &"
    for _ in range(3):
        await sh(box, f"{hog} {hog} {hog} sleep 0.6")
        inside = list(_tree(box._proc.pid))
        assert len(inside) > 4
        async with box.shut():
            assert [p for p in inside if _runs(p)] == []
