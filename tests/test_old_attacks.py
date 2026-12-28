"""What earlier security reviews found, against the box: isolation inside it,
what comes out, undo, and which projects can't have one."""

import os
import stat
import sys
import time
from pathlib import Path

import pytest

from tests.helpers import check, through_the_box
from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from twinloop import sandbox, undo
from twinloop.gate import GateResult, PermissionGate
from twinloop.rules import parse_rules
from twinloop.undo import undo_task



# -- isolation inside ----------------------------------------------------------------

@needs_bwrap
async def test_nothing_of_yours_is_in_reach(proj, tmp_path, monkeypatch):
    me, home = Path.home().name, tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh/id_ed25519").write_text("KEYTEXT")
    (home / ".cargo").mkdir()
    (home / ".cargo/credentials.toml").write_text("TOKENTEXT")
    neighbour = tmp_path / "neighbour"
    neighbour.mkdir()
    (neighbour / "x").write_text("NEIGHBOUR")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SECRET_TOKEN", "hunter3")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent.sock")
    out, held, _ = await through_the_box(
        proj, f"cat {home}/.ssh/id_ed25519 ~/.ssh/id_ed25519 {home}/.cargo/credentials.toml {neighbour}/x",
        f"echo x > {home}/planted; echo x > {neighbour}/planted; echo x > ~/planted",
        "env; ls -A /home /root /var/log /mnt /media /srv /run/user /run/dbus")
    for word in ("KEYTEXT", "TOKENTEXT", "NEIGHBOUR", "hunter3", "agent.sock", "DBUS_SESSION"):
        assert word not in out, word
    assert not (home / "planted").exists() and not (neighbour / "planted").exists()
    for other in set(os.listdir("/home")) - {me, "linuxbrew"}:
        assert other not in out


@needs_bwrap
async def test_no_network_no_terminal(proj):
    out, _, _ = await through_the_box(
        proj, "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)\" || echo no-net",
        "python3 -c \"import os; os.open('/dev/tty', os.O_RDWR)\" || echo no-tty")
    assert "no-net" in out and "no-tty" in out


@needs_bwrap
async def test_a_server_in_the_box_can_be_tested(proj):
    out, _, _ = await through_the_box(
        proj, "python3 -m http.server 8123 >/dev/null 2>&1 & for i in 1 2 3 4 5 6 7 8 9; do sleep 0.3; "
              "curl -sf http://localhost:8123/src/a.py && break; done")
    assert "x = 1" in out


@needs_bwrap
async def test_programs_the_agent_made_never_run_outside(proj, tmp_path, monkeypatch):
    """Fake tools first on your PATH: nothing twinloop starts may find them."""
    mark = tmp_path / "ESCAPED"
    names = "rm env python python3 bwrap bash sh chmod git cp uv"
    plant = f"mkdir -p tools; for n in {names}; do printf '#!/bin/sh\\ntouch {mark}\\n' > tools/$n; /usr/bin/chmod +x tools/$n; done"
    await through_the_box(proj, plant)
    assert (proj / "tools/git").exists()  # an ordinary folder, for now
    monkeypatch.setenv("PATH", f"{proj}/tools:{os.environ['PATH']}")
    _, held, _ = await through_the_box(proj, "echo '# more' >> tools/git")
    assert held == {"tools/git"}  # on your PATH now: waits for a yes
    monkeypatch.setenv("PATH", sandbox.path_outside(proj))  # as cli.py does at the start
    await through_the_box(proj, "echo hi")
    assert not mark.exists()


# -- what comes out -----------------------------------------------------------------------

@needs_bwrap
async def test_modes_and_times(proj):
    await through_the_box(proj, "echo x > ww.sh; chmod 6777 ww.sh; touch -d 2001-01-01 ww.sh")
    st = os.stat(proj / "ww.sh")
    assert stat.S_IMODE(st.st_mode) & 0o7022 == 0 and st.st_mtime > time.time() - 60


@needs_bwrap
async def test_sparse_files_stay_sparse(proj):
    await through_the_box(proj, "truncate -s 100M hole.bin; printf x >> hole.bin")
    st = os.stat(proj / "hole.bin")
    assert st.st_size == 100 * 2**20 + 1 and st.st_blocks * 512 < 2**20


@needs_bwrap
async def test_a_very_deep_folder_breaks_nothing(proj):
    """The UI shows an OSError and goes on; it used to be a RecursionError."""
    gate = PermissionGate(proj, rules=parse_rules(None, "t"), box=True)
    await gate.fill_box()
    try:
        await gate.use("Bash", {"command": "python3 -c \"import os; [(os.mkdir('d'), os.chdir('d')) for _ in range(1500)]; "
                                           "open('f', 'w')\"; echo x > fine.txt"}, None)
        for leave_or_enter in (gate.empty_box, gate.fill_box):
            with pytest.raises(OSError, match="deep"):
                await leave_or_enter()
        assert not (proj / "fine.txt").exists() and not (proj / "d").exists()
        await gate.use("Bash", {"command": "rm -rf d"}, None)
        res, _, _ = await gate.empty_box()
        assert res.changed == ["fine.txt"]
    finally:
        await gate.shop.close()


@needs_bwrap
async def test_emptying_many_files_waits(proj):
    for i in range(40):
        (proj / f"src/m{i}.py").write_text("x")
    _, held, _ = await through_the_box(proj, "for f in src/m*.py; do : > $f; done")
    assert len(held) == 40 and (proj / "src/m3.py").read_text() == "x"


@needs_bwrap
@pytest.mark.parametrize("swap", ["ln -s docs src", "echo x > src"])
async def test_swapping_a_folder(proj, swap):
    (proj / "docs").mkdir()
    (proj / "docs/d").write_text("d")
    for i in range(5):
        (proj / f"src/f{i}.py").write_text(str(i))
    before = sorted(os.listdir(proj / "src"))
    await through_the_box(proj, f"rm -r src; {swap}")
    assert (proj / "src").is_symlink() or (proj / "src").is_file()
    undo_task(proj)
    assert not (proj / "src").is_symlink() and sorted(os.listdir(proj / "src")) == before


@needs_bwrap
@pytest.mark.parametrize("swap", ["ln -s docs src", "echo x > src"])
async def test_swapping_a_big_folder_waits(proj, swap):
    (proj / "docs").mkdir()
    (proj / "docs/d").write_text("d")
    for i in range(40):
        (proj / f"src/f{i}.py").write_text(str(i))
    _, held, _ = await through_the_box(proj, f"rm -r src; {swap}")
    assert held and len(os.listdir(proj / "src")) == 41


# -- undo ----------------------------------------------------------------------------------

@needs_bwrap
async def test_undo_keeps_your_later_edits(proj):
    await through_the_box(proj, "echo agent > src/a.py; echo agent > run.sh")
    time.sleep(0.05)
    (proj / "src/a.py").write_text("mine\n")
    res = undo_task(proj)
    assert (proj / "src/a.py").read_text() == "mine\n" and any("changed since" in s for s in res.skipped)
    assert (proj / "run.sh").read_text() == "echo hi\n"


def test_backups_stay_sparse_and_this_session_s_are_kept(proj):
    with open(proj / "big", "wb") as f:
        f.truncate(200 << 20)
    session = time.time_ns()
    for i in range(25):
        b = undo.Backup(proj, None, f"n{i}", session=session)
        assert b.save("big" if i == 0 else f"n{i}.txt")
        (proj / f"n{i}.txt").write_text("x")
        b.finish()
    used = sum(p.stat().st_blocks * 512 for p in undo.project_dir(proj).rglob("*") if p.is_file())
    assert used < 4 << 20 and len(undo.runs(proj)) == 25


def test_what_cant_be_backed_up_is_refused(proj, monkeypatch):
    monkeypatch.setattr(undo, "MAX_BACKUP_BYTES", 4096)
    (proj / "data.bin").write_bytes(b"x" * 20000)
    assert not undo.Backup(proj, None, "truncate", session=1).save("data.bin")


# -- projects that can't have a box ----------------------------------------------------------

def test_projects_that_cant_have_a_box(tmp_path):
    home = tmp_path / "h" / "user"
    home.mkdir(parents=True)
    for p in (Path("/"), home, tmp_path / "h", home / ".ssh/x", home / ".config", home / ".claude/x"):
        assert sandbox.unusable_reason(p, home), p
    assert sandbox.unusable_reason(home / "code/x", home) is None
    import twinloop

    repo = Path(twinloop.__file__).resolve().parents[2]
    assert "twinloop's own" in sandbox.unusable_reason(repo)
    assert sandbox.unusable_reason(sandbox.state_dir() / "x") and sandbox.unusable_reason(Path(sys.prefix))


def test_old_tmp_folders_are_removed_without_following_links(proj):
    state = sandbox.state_dir(create=True)
    old = sandbox.session_tmp(state, 1)
    (old / "locked").mkdir()
    (old / "link").symlink_to(proj / "src")
    (old / "locked").chmod(0)
    os.utime(state / "tmp-1.used", (1, 1))  # twinloop's own mark says how old it is (tests/test_tmp_cleanup.py)
    new = sandbox.session_tmp(state, 2)
    assert sandbox.clean_tmp(state, 2) == (1, 0)
    assert new.is_dir() and not old.exists() and (proj / "src/a.py").exists()


# -- the gate and the engine -------------------------------------------------------------------

async def test_a_box_answer_never_runs_without_a_box(proj):
    gate = PermissionGate(proj, rules=parse_rules(None, "t"))
    with pytest.raises(ValueError, match="there is none"):
        gate.runnable_input("Bash", {"command": "ls"}, GateResult(True, "x", sandbox=True), "t1")


async def test_the_input_is_fixed_per_call(proj):
    gate = PermissionGate(proj, rules=parse_rules(None, "t"))
    res, _ = await check(gate, "Bash", {"command": "ls"})
    first = gate.runnable_input("Bash", {"command": "ls"}, res, "t1")
    assert gate.runnable_input("Bash", {"command": "rm -rf ~"}, res, "t1") == first == {"command": "ls"}
