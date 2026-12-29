"""What the tests themselves rely on."""

import os
import subprocess
import time

from tests.helpers import running
from twinloop import sandbox


def test_running_sees_what_lost_its_parent_but_not_other_workers(monkeypatch):
    """The tests that nothing outlives the box count programs with it, while other workers start theirs."""
    mark = f"9{os.getpid()}.5"
    there = lambda: [pid for pid, line in running().items() if line == f"sleep\0{mark}\0".encode()]  # noqa: E731
    subprocess.run(["/bin/sh", "-c", f"setsid sleep {mark} >/dev/null 2>&1 &"], check=True)  # its parent ends at once
    child = subprocess.Popen(["sleep", mark])
    try:
        for _ in range(100):
            if len(there()) == 2:
                break
            time.sleep(0.02)
        assert len(there()) == 2
        # Seen from a worker next to this one: only the lost one could be its own.
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        me = os.getpid()
        monkeypatch.setattr(os, "getpid", lambda: -1)
        monkeypatch.setattr(os, "getppid", lambda: me)
        assert len(there()) == 1 and str(child.pid) not in there()
    finally:
        monkeypatch.undo()
        for pid in there():
            os.kill(int(pid), 9)
        child.wait()


def test_running_leaves_out_what_lost_its_parent_in_a_box_of_another_worker(tmp_path, monkeypatch):
    """When a box closes, what ran in it has no parent for a moment. A test in another worker
    that counted programs just then took them for its own, and failed once in some full runs."""
    assert sandbox.bwrap_path(), "this test needs bubblewrap"
    mark = f"8{os.getpid()}.5"
    there = lambda: [pid for pid, line in running().items() if line == f"sleep\0{mark}\0".encode()]  # noqa: E731
    mine = tmp_path / "popen-gw99" / "proj"  # as pytest-xdist names the folders of worker gw99
    mine.mkdir(parents=True)
    subprocess.run(["/bin/sh", "-c", f"setsid {sandbox.bwrap_path()} --dev-bind / / --bind {mine} {mine} sleep {mark} >/dev/null 2>&1 &"], check=True)
    try:
        for _ in range(250):
            if there():
                break
            time.sleep(0.02)
        assert len(there()) == 1  # without workers, every program is this test's
        monkeypatch.setattr(os, "getpid", lambda: -1)
        monkeypatch.setattr(os, "getppid", lambda: -2)
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw99")
        assert len(there()) == 1, "in a box of this worker's: it counts"
        monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw98")
        assert there() == [], "in a box of another worker's"
    finally:
        monkeypatch.undo()
        for pid in there():
            os.kill(int(pid), 9)
