"""The folders door (`:open`): only you open it, the agent gets a copy to read,
and nothing in it reaches your folder or shows what it shouldn't."""

import os
import shutil
import socket
import subprocess

import pytest

from tests.test_access import typed
from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate, read, sh, write  # noqa: F401
from tests.config_help import config, folders
from twinloop import configfile, folderdoor
from twinloop.events import Done
from twinloop.rules import parse_rules
from twinloop.ui import Repl

pytestmark = needs_bwrap


@pytest.fixture
def home(gate, tmp_path):  # noqa: F811
    gate.shop.home = tmp_path.resolve()  # /tmp itself is never opened
    return gate.shop.home


@pytest.fixture
def lib(home):
    p = home / "lib"
    (p / "src").mkdir(parents=True)
    (p / "src/code.py").write_text("ANSWER = 42\n")
    (p / ".env").write_text("TOKEN=s3cret\n")
    (p / "server.key").write_text("-----BEGIN PRIVATE KEY-----")
    return p


async def opened(gate, *folders):  # noqa: F811
    for f in folders:
        folderdoor.open_(str(f), gate.shop.home, gate.project_root)
    assert await gate.fill_box() == []


async def test_you_open_it_and_the_agent_reads_a_copy(gate, log, lib):  # noqa: F811
    assert (await read(gate, lib / "src/code.py")).error
    text = await config(gate, log, folders(lib)) + await typed(gate, log, ":access")
    assert f"✓ {lib}" in text and "server.key" in text and "a copy; you opened it" in text
    assert "can leave through every door" in text
    assert "ANSWER = 42" in (await read(gate, lib / "src/code.py")).text
    assert "1 open folder" in __import__("twinloop.access", fromlist=["one_line"]).one_line(gate)
    assert "also open, to read" in await typed(gate, log)  # at each start
    assert "closed, because .twinloop.local.toml doesn't ask for it any more" in await config(gate, log, "")
    assert (await read(gate, lib / "src/code.py")).error
    assert not list((gate.box.dir / "open").glob("*"))  # the copy is gone too
    assert ":open is gone: a folder is a line under [doors] folders in your settings now · :config" in await typed(gate, log, f":open {lib}")
    assert folderdoor.listed(gate.shop.home, gate.project_root) == ([], [])


async def test_it_cant_be_changed(gate, lib):  # noqa: F811
    await opened(gate, lib)
    before = sorted(p.relative_to(lib) for p in lib.rglob("*"))
    assert (await write(gate, lib / "src/code.py", "evil")).error
    await sh(gate, f"cd {lib}; echo evil > src/code.py; echo evil > new; rm -rf src; chmod -R 777 .; ln -s /etc x; mkdir -p .git")
    assert (lib / "src/code.py").read_text() == "ANSWER = 42\n" and sorted(p.relative_to(lib) for p in lib.rglob("*")) == before
    assert "ANSWER" in (await read(gate, lib / "src/code.py")).text
    res, _, _ = await gate.empty_box()
    assert not res.changed and not res.held


async def test_secrets_sockets_and_links_out_stay_out(gate, lib, home):  # noqa: F811
    (home / "private").mkdir()
    (home / "private/diary").write_text("DIARY")
    os.symlink(home / "private", lib / "way-out")
    os.symlink(home / "private/diary", lib / "diary")
    here = os.open(lib, os.O_PATH)
    s = socket.socket(socket.AF_UNIX)
    s.bind(f"/proc/self/fd/{here}/agent.v1")  # a name that says nothing
    os.mkfifo(lib / "pipe")
    await opened(gate, lib)
    out = (await sh(gate, f"cd {lib}; ls -A; cat .env server.key diary way-out/diary; grep -r . {lib} {home}"))[2]
    s.close()
    os.close(here)
    assert "code.py" in out and "agent.v1" not in out and "pipe" not in out
    assert "s3cret" not in out and "PRIVATE KEY" not in out and "DIARY" not in out


async def test_a_secret_made_while_it_is_open_doesnt_show_up(gate, lib):  # noqa: F811
    """It's a copy, not a window: nothing in your folder appears by itself."""
    await opened(gate, lib)
    await read(gate, lib / "src/code.py")
    (lib / "later").write_text("LATER")
    (lib / "id_rsa").write_text("KEY")
    assert "LATER" not in (await sh(gate, f"cat {lib}/later {lib}/id_rsa"))[2]
    await gate.fill_box()  # the next task
    out = (await sh(gate, f"cat {lib}/later {lib}/id_rsa"))[2]
    assert "LATER" in out and "KEY" not in out


async def test_your_rules_count_in_there(gate, lib):  # noqa: F811
    (lib / "customers.csv").write_text("ALICE")
    gate.rules = parse_rules({"deny": [f"Read({lib}/src/**)", "Read(**/customers.csv)"]}, "t")
    await opened(gate, lib)
    out = (await sh(gate, f"ls -R {lib}; cat {lib}/src/code.py {lib}/customers.csv"))[2]
    assert "ANSWER" not in out and "ALICE" not in out


async def test_its_git_can_be_read_without_running_your_programs(gate, lib, home):  # noqa: F811
    subprocess.run(["git", "init", "-q", str(lib)], check=True)
    subprocess.run([*GIT, "-C", str(lib), "add", "src"], check=True)
    subprocess.run([*GIT, "-C", str(lib), "commit", "-qm", "first words"], check=True)
    config = lib / ".git/config"
    config.write_text(config.read_text() + f'[core]\n\tfsmonitor = "touch {home}/ran; false"\n'
                      '[remote "o"]\n\turl = https://me:hunter2@example.com/x\n')
    await opened(gate, lib)
    out = (await sh(gate, f"cd {lib} && git log --oneline && git status --short && git config -l"))[2]
    assert "first words" in out and "hunter2" not in out and not (home / "ran").exists()
    await sh(gate, f"cd {lib} && git -c user.name=x -c user.email=x commit --allow-empty -m evil; git config a.b c")
    assert len(subprocess.run(["git", "-C", str(lib), "log", "--oneline"], capture_output=True, text=True).stdout.splitlines()) == 1


@pytest.mark.parametrize("path", ["~", "/", "/etc", "~/..", "~/.ssh", "~/.config/app", "~/.local/share", "~/.cache", "~/proj", "~/proj/src",
                                  "/usr/share", "/proc/self/root", "/tmp", "~/missing", "~/lib/src/code.py", "lib", "~/link-to-ssh"])
async def test_what_cant_be_opened(gate, home, lib, proj, log, path):  # noqa: F811
    assert proj == home / "proj"
    for d in (".ssh", ".config/app", ".local/share", ".cache"):
        (home / d).mkdir(parents=True, exist_ok=True)
    os.symlink(home / ".ssh", home / "link-to-ssh")
    if path == "lib":
        with pytest.raises(ValueError, match="must be a full path"):
            configfile.add(proj, "folders", {"path": path})
    else:
        text = await config(gate, log, folders(path))
        assert "✓ " not in text and ("not opened" in text or "ignoring [doors]" in text)
    assert folderdoor.listed(home, proj) == ([], [])


async def test_overlapping_folders_and_twice(gate, home, lib, proj):  # noqa: F811
    folderdoor.open_("~/lib/src", home, proj)
    folderdoor.open_("~/lib/src/", home, proj)
    with pytest.raises(ValueError, match="overlaps"):
        folderdoor.open_("~/lib", home, proj)
    assert [f.path for f in folderdoor.listed(home, proj)[0]] == [str(lib / "src")]
    assert folderdoor.listed(home, home / "other") == ([], [])  # only for this project


async def test_a_folder_that_became_a_link_is_left_out(gate, home, lib, log):  # noqa: F811
    (home / ".ssh").mkdir()
    (home / ".ssh/words").write_text("PASSPHRASE")
    await opened(gate, lib)
    shutil.rmtree(lib)
    os.symlink(home / ".ssh", lib)
    await gate.fill_box()
    assert "PASSPHRASE" not in (await sh(gate, f"cat {lib}/words"))[2]
    assert "link" in await typed(gate, log, ":access") and "not in the box" in await typed(gate, log)
    assert folderdoor.close(str(lib), home, gate.project_root) == str(lib)  # it can still be closed


async def test_too_big_or_unreadable_says_so(gate, home, lib, proj, log, monkeypatch):  # noqa: F811
    monkeypatch.setattr(folderdoor, "MAX_FILES", 2)
    assert "open a smaller folder" in await config(gate, log, folders(lib))
    await config(gate, log, "")
    monkeypatch.setattr(folderdoor, "MAX_FILES", 100)
    await opened(gate, lib)
    monkeypatch.setattr(folderdoor, "MAX_FILES", 2)  # it grew since
    await gate.fill_box()
    assert (await read(gate, lib / "src/code.py")).error and not (await read(gate, proj / "src/a.py")).error
    assert "smaller" in gate.shop.folder_notes[0]


async def test_it_never_covers_something_else_in_the_box(gate, lib, home, log):  # noqa: F811
    from twinloop import tooldoor

    tooldoor.add(str(lib / "src"), home, gate.project_root)
    text = await config(gate, log, folders(lib))
    assert "not in the box" in text and "overlaps it" in text
    assert gate.shop.folders == [] and "42" in (await read(gate, lib / "src/code.py")).text


async def test_the_check_of_a_goal_sees_it_too(gate, lib):  # noqa: F811
    await opened(gate, lib)
    res, _ = await gate.run_check(f"grep -q 42 {lib}/src/code.py && ! touch {lib}/x", 20)
    assert res.passed, res.output


async def test_the_agent_cant_open_one(gate, lib, home):  # noqa: F811
    """Not with its tools, and not by writing the list."""
    from twinloop.memory import state_home

    listfile = state_home() / "folders.json"
    await write(gate, listfile, f'{{"{gate.project_root}": ["{lib}"]}}')
    await sh(gate, f"mkdir -p {listfile.parent}; echo '{{\"{gate.project_root}\": [\"{lib}\"]}}' > {listfile}; :open {lib}")
    await gate.empty_box()
    await gate.fill_box()
    assert not listfile.exists() and (await read(gate, lib / "src/code.py")).error


async def test_the_agent_is_told_once_and_again_in_a_new_conversation(gate, lib, log):  # noqa: F811
    import io

    from tests.test_ui import scripted
    from twinloop.engines.fake import FakeEngine
    from twinloop.inputs import PlainInput

    got = []

    class Engine(FakeEngine):
        async def run(self, task):
            got.append(task)
            yield Done("completed")

    await config(gate, log, folders(lib))
    r = Repl(Engine(gate, []), log, PlainInput(scripted(["one", "two", ":new", "three"])), io.StringIO(), gate=gate)
    await r.loop()
    await config(gate, log, "")
    r.input = PlainInput(scripted(["four", "five"]))
    r.exit_requested = False
    await r.loop()
    assert [("twinloop:" in t, t.splitlines()[-1]) for t in got] == [(True, "one"), (False, "two"), (True, "three"), (True, "four"),
                                                                     (False, "five")]
    assert str(lib) in got[0] and "no other folder" in got[3]
