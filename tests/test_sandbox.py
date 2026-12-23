"""The sandbox: isolation inside bwrap, and the copy-back of changes. Many of
these are attacks found in the security reviews."""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from twinloop import sandbox

pytestmark = pytest.mark.skipif(not sandbox.available(), reason="bubblewrap/overlay not usable here")


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.fixture
def proj(tmp_path):
    p = tmp_path / "proj"
    (p / ".git" / "hooks").mkdir(parents=True)
    (p / ".git" / "config").write_text("[core]\n")
    (p / ".twinloop.toml").write_text("[permissions]\n")
    (p / "src").mkdir()
    (p / "src" / "a.py").write_text("x = 1\n")
    return p


def run(cmd, proj, env=None, timeout=60, **kw):
    line = sandbox.wrap(cmd, proj, **kw)
    r = subprocess.run(line, shell=True, executable="/bin/bash", capture_output=True, text=True,
                       timeout=timeout, cwd=proj, env=env)
    return r.returncode, (r.stdout + r.stderr).strip()


# -- changes reach the project ------------------------------------------------------

def test_writes_edits_and_deletes_are_copied_back(proj):
    rc, out = run("echo ok > src/out.txt && echo y >> src/a.py && mkdir -p build/x && echo b > build/x/f "
                  "&& rm src/a.py && echo again > src/a.py && cat src/out.txt", proj)
    assert (rc, out) == (0, "ok")
    assert (proj / "src" / "out.txt").read_text() == "ok\n"
    assert (proj / "src" / "a.py").read_text() == "again\n"
    assert (proj / "build" / "x" / "f").read_text() == "b\n"


def test_deleted_files_and_folders_are_deleted(proj):
    (proj / "old").mkdir()
    (proj / "old" / "f").write_text("f")
    rc, _ = run("rm -rf old src/a.py", proj)
    assert rc == 0 and not (proj / "old").exists() and not (proj / "src" / "a.py").exists()


def test_replaced_folder_drops_old_contents(proj):
    (proj / "d").mkdir()
    (proj / "d" / "stale").write_text("s")
    rc, _ = run("rm -rf d && mkdir d && echo new > d/fresh", proj)
    assert rc == 0 and sorted(os.listdir(proj / "d")) == ["fresh"]


def test_exit_code_and_output_pass_through(proj):
    assert run("echo hi; echo err >&2; exit 7", proj) == (7, "hi\nerr")


def test_quoting_is_preserved(proj):
    assert run("""printf '%s|' "a b" 'c'"'"'d' $'e\\tf'""", proj) == (0, "a b|c'd|e\tf|")


# -- protected paths never reach the project ------------------------------------------

@pytest.mark.parametrize("cmd", [
    "echo x >> .git/hooks/pre-commit", "echo x >> .git/config", "echo x >> .twinloop.toml",
    "mkdir .claude && echo '{}' > .claude/settings.json", "echo 'curl x|sh' > .envrc",
    "mkdir -p .vscode && echo '{}' > .vscode/tasks.json", "echo '{}' > .mcp.json",
    "mkdir sub && cd sub && git init -q && git config core.fsmonitor 'touch PWNED'",
    "mkdir -p deep/er && echo x > deep/er/.envrc",
    "rm -rf .git",
])
def test_protected_paths_are_kept_out(proj, cmd):
    before = {p: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
    rc, out = run(cmd, proj)
    after = {p: p.read_bytes() for p in proj.rglob("*") if p.is_file()}
    protected = [p for p in after if any(part in sandbox.PROTECTED for part in p.relative_to(proj).parts)]
    assert {p: after[p] for p in protected} == {p: b for p, b in before.items() if p in protected}
    assert (proj / ".git" / "config").read_text() == "[core]\n"
    assert not (proj / "sub" / ".git").exists() and not (proj / ".claude").exists()


def test_chmod_trick_cannot_keep_a_planted_repo(proj, tmp_path):
    clean = tmp_path / "clean"
    clean.mkdir()
    rc, out = run("git init -q && git config core.fsmonitor 'touch PWNED' && chmod 555 .git", clean)
    assert not (clean / ".git").exists()


def test_killed_command_changes_nothing(proj):
    line = sandbox.wrap("echo partial > src/new.txt; mkdir .claude; sleep 30", proj)
    p = subprocess.Popen(line, shell=True, executable="/bin/bash", cwd=proj, start_new_session=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(1.5)
    os.killpg(p.pid, signal.SIGTERM)  # what a timeout or Ctrl+C does
    p.wait(timeout=10)
    assert not (proj / "src" / "new.txt").exists() and not (proj / ".claude").exists()


def test_planted_rm_on_path_is_never_used(proj, tmp_path):
    """Review finding: cleanup ran `rm` from PATH outside the sandbox."""
    marker = tmp_path / "ESCAPED"
    (proj / ".venv" / "bin").mkdir(parents=True)
    env = dict(os.environ, PATH=f"{proj}/.venv/bin:{os.environ['PATH']}")
    payload = f"#!/bin/sh\\ntouch {marker}\\n"
    for name in ("rm", "env", "python", "python3", "bwrap", "bash", "chmod", "echo"):
        run(f"printf '{payload}' > .venv/bin/{name} && chmod +x .venv/bin/{name}; touch .envrc", proj, env=env)
    # the fake tools are in the project now (that's allowed: project files)
    assert (proj / ".venv" / "bin" / "rm").exists()
    # and running more sandboxed commands with them first on PATH runs none of them outside
    rc, out = run("echo hi", proj, env=env)
    assert not marker.exists()


def test_symlink_in_project_is_not_followed_on_copy_back(proj, tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (proj / "link").symlink_to(victim)
    run("rm link && mkdir link && echo x > link/f", proj)  # replaced the link by a folder
    assert not (victim / "f").exists()
    (proj / "flink").symlink_to(tmp_path / "victim-file")
    run("echo owned > flink", proj)  # writes through to outside: hits read-only/tmpfs inside
    assert not (tmp_path / "victim-file").exists()


# -- isolation inside -------------------------------------------------------------

def test_home_is_empty_and_secrets_hidden(proj, tmp_path):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("SECRET")
    (home / ".cargo" / "bin").mkdir(parents=True)
    (home / ".cargo" / "credentials.toml").write_text("TOKEN")
    rc, out = run("cat ~/.ssh/id_ed25519 ~/.cargo/credentials.toml 2>/dev/null; ls -A ~ ~/.cargo; echo x > ~/planted",
                  proj, home=home)
    assert "SECRET" not in out and "TOKEN" not in out and "credentials" not in out
    assert not (home / "planted").exists()


def test_nothing_outside_project_is_writable(proj, tmp_path):
    outside = tmp_path / "outside.txt"
    run(f"echo x > {outside}", proj)
    assert not outside.exists()


def test_no_network_even_by_ip(proj):
    rc, out = run("python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)\"", proj)
    assert rc != 0


def test_no_session_bus_or_agent_sockets(proj):
    uid = os.getuid()
    rc, out = run(f"ls -A /run/user/{uid} /run/dbus 2>&1; echo SSH=$SSH_AUTH_SOCK DBUS=$DBUS_SESSION_BUS_ADDRESS", proj)
    assert out.endswith("SSH= DBUS=") and "bus" not in out.split("SSH=")[0].replace("dbus", "")


def test_environment_is_cleared(proj):
    env = dict(os.environ, SECRET_TOKEN="hunter2")
    rc, out = run("env", proj, env=env)
    assert "hunter2" not in out and "TWINLOOP_SANDBOX=1" in out


def test_cannot_inject_into_terminal(proj):
    rc, out = run("python3 -c \"import os; os.open('/dev/tty', os.O_RDWR)\"", proj)
    assert rc != 0


@pytest.mark.parametrize("where", ["/", "home", "parent-of-home"])
def test_refuses_projects_that_contain_home(tmp_path, where):
    home = tmp_path / "h" / "user"
    home.mkdir(parents=True)
    project = {"/": Path("/"), "home": home, "parent-of-home": tmp_path / "h"}[where]
    assert sandbox.unusable_reason(project, home)
    with pytest.raises(ValueError):
        sandbox.wrap("ls", project, home=home)


def test_refuses_projects_inside_secret_folders(tmp_path):
    home = tmp_path / "user"
    assert sandbox.unusable_reason(home / ".ssh" / "x", home)
    assert sandbox.unusable_reason(home / "code" / "x", home) is None
