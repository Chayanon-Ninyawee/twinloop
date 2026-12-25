"""What the tests themselves rely on."""

import os
import subprocess
import time

from tests.helpers import running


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
