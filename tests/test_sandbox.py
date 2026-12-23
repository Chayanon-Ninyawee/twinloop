import os
import subprocess
from pathlib import Path

import pytest

from twinloop import sandbox

pytestmark = pytest.mark.skipif(not sandbox.available(), reason="bubblewrap not usable here")


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "proj"
    (p / ".git" / "hooks").mkdir(parents=True)
    (p / ".twinloop.toml").write_text("[permissions]\n")
    (p / "src").mkdir()
    return p


def run(cmd, proj, **kw):
    r = subprocess.run(sandbox.wrap(cmd, proj, **kw), shell=True, capture_output=True, text=True, timeout=60, cwd=proj)
    return r.returncode, (r.stdout + r.stderr).strip()


def test_can_write_inside_project(proj):
    assert run("echo ok > src/out.txt && cat src/out.txt", proj) == (0, "ok")
    assert (proj / "src" / "out.txt").read_text() == "ok\n"


@pytest.mark.parametrize("target", [".git/hooks/pre-commit", ".twinloop.toml", ".git/config"])
def test_protected_paths_read_only(proj, target):
    rc, out = run(f"echo x >> {target}", proj)
    assert rc != 0 and "Read-only" in out


def test_protected_path_created_later_is_still_blocked(proj):
    rc, out = run("mkdir .claude && echo x > .claude/settings.json && ln -s /etc .envrc; exit 3", proj)
    # .claude/.envrc did not exist when the sandbox started: removed afterwards
    assert not (proj / ".claude").exists() and not os.path.lexists(proj / ".envrc")
    assert rc == 3 and "removed" in out
    assert Path("/etc/hostname").exists() or Path("/etc").is_dir()  # symlink removed, not its target


def test_home_is_empty_and_writes_vanish(proj, tmp_path):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("SECRET")
    (home / ".local" / "bin").mkdir(parents=True)
    rc, out = run("cat ~/.ssh/id_ed25519 2>/dev/null; ls -A ~; echo x > ~/planted", proj, home=home)
    assert "SECRET" not in out and ".ssh" not in out.split() and ".local" in out.split()
    assert not (home / "planted").exists()


def test_nothing_outside_project_is_writable(proj, tmp_path):
    outside = tmp_path / "outside.txt"
    rc, _ = run(f"echo x > {outside}", proj)
    assert not outside.exists()  # /tmp is a private tmpfs inside; elsewhere is read-only


def test_no_network_even_by_ip(proj):
    rc, out = run("python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)\"", proj)
    assert rc != 0 and ("unreachable" in out.lower() or "errno" in out.lower())


def test_no_session_bus_or_agent_sockets(proj):
    uid = os.getuid()
    rc, out = run(f"ls -A /run/user/{uid} 2>&1; echo SSH=$SSH_AUTH_SOCK DBUS=$DBUS_SESSION_BUS_ADDRESS", proj)
    assert "bus" not in out.split("SSH=")[0] and out.endswith("SSH= DBUS=")


def test_environment_is_cleared(proj):
    env = dict(os.environ, SECRET_TOKEN="hunter2")
    rc, out = run("env", proj, env=env)
    assert "hunter2" not in out and "TWINLOOP_SANDBOX=1" in out


def test_cannot_inject_into_terminal(proj):
    # --new-session: no controlling terminal to push keystrokes into
    rc, out = run("python3 -c \"import os; os.open('/dev/tty', os.O_RDWR)\"", proj)
    assert rc != 0


def test_quoting_is_preserved(proj):
    assert run("""printf '%s|' "a b" 'c'"'"'d' $'e\\tf'""", proj) == (0, "a b|c'd|e\tf|")
