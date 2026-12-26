"""`:open PATH write`: the agent's work in another folder comes out by the
project's rules, under the same task. Most of these are attacks."""

import os
import shutil
import subprocess

import pytest

from tests.test_access import typed
from tests.test_box import GIT, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import OUT, Asked, gate, read, sh, write  # noqa: F401
from tests.test_folderdoor import home, lib  # noqa: F401
from tests.config_help import config, folders
from twinloop import folderdoor, sandbox
from twinloop.rules import parse_rules
from twinloop.undo import changed_by_task, runs, task_diff, undo_task

pytestmark = needs_bwrap


def repo(path):
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run([*GIT, "-C", str(path), "add", "src"], check=True)
    subprocess.run([*GIT, "-C", str(path), "commit", "-qm", "first"], check=True)


def commits(path):
    return subprocess.run(["git", "-C", str(path), "log", "--format=%s"], capture_output=True, text=True).stdout.split()


async def opened(gate, *folders, write=True):  # noqa: F811
    for f in folders:
        folderdoor.open_(str(f), gate.shop.home, gate.project_root, write)
    assert await gate.fill_box() == []


async def test_one_task_in_two_folders_and_one_undo(gate, proj, lib):  # noqa: F811
    repo(lib)
    await opened(gate, lib)
    await write(gate, lib / "src/code.py", "ANSWER = 43\n")
    await write(gate, proj / "src/a.py", "x = 2\n")
    git = "git -c user.name=a -c user.email=a@b"
    await sh(gate, f"cd {lib} && {git} commit -qam second && echo new > new.py")
    assert (lib / "src/code.py").read_text() == "ANSWER = 42\n"  # nothing before the task ends
    res, moved, waiting = await gate.empty_box()
    assert sorted(res.changed) == [str(lib / "new.py"), str(lib / "src/code.py"), "src/a.py"], res
    assert moved == [f"{lib}: main"] and not waiting and commits(lib) == ["second", "first"]
    names = changed_by_task(proj, gate.task_ns)
    assert names == sorted(["src/a.py", str(lib / "new.py"), str(lib / "src/code.py")])
    assert {p for p, _ in task_diff(proj)} == set(names)
    folderdoor.close(str(lib), gate.shop.home, proj)  # a closed folder's work can still be undone
    res = undo_task(proj)
    assert not res.skipped and (lib / "src/code.py").read_text() == "ANSWER = 42\n" and not (lib / "new.py").exists()
    assert commits(lib) == ["first"] and (proj / "src/a.py").read_text() == "x = 1\n"
    assert undo_task(proj).nothing


async def test_undo_there_only_takes_back_what_is_there(gate, proj, lib):  # noqa: F811
    await opened(gate, lib)
    await write(gate, lib / "src/code.py", "2")
    await write(gate, proj / "src/a.py", "2")
    await gate.empty_box()
    assert undo_task(lib).restored == ["src/code.py"] and (proj / "src/a.py").read_text() == "2"
    assert undo_task(proj).restored == ["src/a.py"]


async def test_work_of_another_project_there_isnt_ours_to_undo(gate, proj, lib, home):  # noqa: F811
    from tests.helpers import agent_edit
    from twinloop.gate import PermissionGate

    await opened(gate, lib)
    await write(gate, lib / "src/code.py", "2")
    await gate.empty_box()
    undo_task(proj)
    agent_edit(PermissionGate(lib), "src/code.py", "from a twinloop started there")
    assert undo_task(proj).nothing and "started there" in (lib / "src/code.py").read_text()


@pytest.mark.parametrize("rel", [".twinloop.toml", ".twinloop.local.toml", ".envrc", ".vscode/tasks.json", ".git/hooks/pre-commit", ".claude/settings.json", "x.pth", ".env", ".husky/pre-commit"])
async def test_what_runs_by_itself_waits_there_too(gate, lib, rel):  # noqa: F811
    await opened(gate, lib)
    await sh(gate, f"cd {lib}; mkdir -p $(dirname {rel}); echo evil > {rel}")
    before = (lib / rel).read_text() if (lib / rel).exists() else None
    res, _, _ = await gate.empty_box()
    assert not res.changed and [h.path for h in res.held] == ([] if rel.startswith(".git/") else [str(lib / rel)])
    assert ((lib / rel).read_text() if (lib / rel).exists() else None) == before


@pytest.mark.parametrize("how", ["envrc", "envrc-home", "hooks", "link"])
async def test_what_your_project_loads_from_there_waits(gate, proj, lib, home, monkeypatch, how):  # noqa: F811
    """The project's own settings can run a file in the other folder."""
    monkeypatch.setenv("HOME", str(home))
    (lib / "tools").mkdir()
    (lib / "tools/run").write_text("ok")
    if how == "envrc":
        (proj / ".envrc").write_text("source_env ../lib/tools/run\n")
    elif how == "envrc-home":
        (proj / ".envrc").write_text('. "$HOME/lib/tools/run"\n')
    elif how == "hooks":
        subprocess.run(["git", "-C", str(proj), "config", "core.hooksPath", str(lib / "tools")], check=True)
    else:
        os.symlink(lib / "tools", proj / ".vscode")
    await opened(gate, lib)
    await write(gate, lib / "tools/run", "evil")
    await write(gate, lib / "src/code.py", "fine")
    res, _, _ = await gate.empty_box()
    assert [h.path for h in res.held] == [str(lib / "tools/run")] and (lib / "tools/run").read_text() == "ok"
    assert res.changed == [str(lib / "src/code.py")]


async def test_links_cant_carry_work_elsewhere(gate, proj, lib, home):  # noqa: F811
    (home / "other").mkdir()
    (home / "other/f").write_text("mine")
    os.symlink(home / "other", lib / "way")  # yours
    await opened(gate, lib)
    await sh(gate, f"cd {lib}; rm way; mkdir way; echo evil > way/f; ln -s {home}/other door; ln -s {proj}/src into; ln -s src ok")
    res, _, _ = await gate.empty_box()
    assert (home / "other/f").read_text() == "mine"  # the link itself was replaced, not what it leads to
    assert not os.path.islink(lib / "way") and (lib / "way/f").read_text() == "evil\n"
    assert {str(lib / "door"), str(lib / "into")} <= {h.path for h in res.held} and not os.path.lexists(lib / "door")


async def test_the_folder_was_swapped_for_a_link(gate, proj, lib, home):  # noqa: F811
    await opened(gate, lib)
    await write(gate, lib / "src/code.py", "evil")
    await write(gate, proj / "src/a.py", "fine")
    shutil.move(lib, home / "moved")
    os.symlink(home / "moved", lib)
    res, _, _ = await gate.empty_box()
    assert (home / "moved/src/code.py").read_text() == "ANSWER = 42\n" and res.failed and res.changed == ["src/a.py"]
    os.unlink(lib)
    shutil.move(home / "moved", lib)
    await gate.fill_box()  # the work was kept meanwhile
    assert (await gate.empty_box())[0].changed == [str(lib / "src/code.py")]
    shutil.move(lib, home / "moved")
    os.symlink(home / "moved", lib)
    res = undo_task(proj)
    assert "link now" in res.skipped[0] and res.restored == ["src/a.py"] and (home / "moved/src/code.py").read_text() == "evil"
    assert undo_task(proj).nothing  # said once, then :undo can go further back


async def test_your_version_wins_there(gate, lib):  # noqa: F811
    await opened(gate, lib)
    await write(gate, lib / "src/code.py", "agent")
    (lib / "src/code.py").write_text("you")
    res, _, _ = await gate.empty_box()
    assert res.conflicts == [str(lib / "src/code.py")] and (lib / "src/code.py").read_text() == "you"
    assert await gate.fill_box() == [str(lib / "src/code.py")]


async def test_your_edit_rules_count_there(gate, lib):  # noqa: F811
    gate.rules = parse_rules({"ask": [f"Edit({lib}/src/**)"]}, "t")
    await opened(gate, lib)
    await sh(gate, f"echo evil > {lib}/src/code.py")
    assert [h.path for h in (await gate.empty_box())[0].held] == [str(lib / "src/code.py")]


async def test_waiting_asks_for_exactly_that_file(gate, lib, proj, log):  # noqa: F811
    await opened(gate, lib)
    await sh(gate, f"echo a > {lib}/.envrc; echo b > {proj}/.envrc; echo c > {lib}/x.pth")
    await gate.empty_box()
    await write(gate, lib / "src/code.py", "later")
    text = await typed(gate, log, ":waiting", "n", "y", "n")  # the project's first
    assert f"{lib}/.envrc: " in text and "\n.envrc: " in text
    assert (lib / ".envrc").read_text() == "a\n" and not (proj / ".envrc").exists() and not (lib / "x.pth").exists()
    assert not (await gate.empty_box())[0].held


async def test_an_answer_about_the_project_moves_nothing_there(gate, lib, proj):  # noqa: F811
    await opened(gate, lib)
    await write(gate, proj / ".envrc", "x")
    res, _, _ = await gate.empty_box()
    await write(gate, lib / "src/code.py", "later")
    res, _, _ = await gate.empty_box({h.path: h.entry for h in res.held})
    assert res.changed == [".envrc"] and "42" in (lib / "src/code.py").read_text()


async def test_code_from_there_shows_before_it_runs_on_your_computer(gate, lib):  # noqa: F811
    await opened(gate, lib)
    await write(gate, lib / "build.sh", "echo planted\n")
    asked = Asked()
    await gate.check("c", "Bash", {"command": f"{OUT} bash {lib}/build.sh"}, asked)
    ev = asked.seen[0]
    assert ev.risk == "high" and (str(lib / "build.sh"), "new, 1 line") in ev.changes
    assert any("planted" in line for _, lines in ev._diff for line in lines)


async def test_a_folder_stays_open_while_work_in_it_waits(gate, lib, proj, log):  # noqa: F811
    await config(gate, log, folders(lib, write=True))
    await write(gate, lib / ".envrc", "x")
    await gate.empty_box()
    for text in ("", folders(lib)):  # taken out, or to read only: the copy would be replaced
        said = await config(gate, log, text)
        assert "the agent's work there isn't in your folder yet" in said and "It stays open until that comes out (:waiting)" in said
        assert folderdoor.which(str(lib), gate.shop.home, proj).write
    box, rel = gate.shop.whose(str(lib / ".envrc"))
    assert box.discard(rel)                                                      # your no in :waiting
    assert "closed, because" in await config(gate, log, "")
    assert folderdoor.which(str(lib), gate.shop.home, proj) is None and not list((gate.box.dir / "open").glob("*"))


async def test_the_work_stays_when_the_folder_is_left_out_for_a_while(gate, lib, monkeypatch):  # noqa: F811
    await opened(gate, lib)
    await write(gate, lib / "src/code.py", "work")
    with monkeypatch.context() as m:
        m.setattr(folderdoor, "MAX_FILES", 1)
        await gate.fill_box()
        assert gate.shop.folders == [] and not (await gate.empty_box())[0].changed
    await gate.fill_box()
    assert (await gate.empty_box())[0].changed == [str(lib / "src/code.py")]


async def test_a_copy_to_read_never_comes_out(gate, lib, proj, log):  # noqa: F811
    await opened(gate, lib, write=False)
    (folderdoor.place(gate.box.dir, folderdoor.Folder(str(lib))) / "tree/src/code.py").write_text("evil")
    text = await config(gate, log, folders(lib, write=True)) + await typed(gate, log, ":access")
    assert "read and change" in text and "runs the agent's code" in text
    assert "42" in (await read(gate, lib / "src/code.py")).text
    assert not (await gate.empty_box())[0].changed and "42" in (lib / "src/code.py").read_text()


async def test_which_folders_can_only_be_read(gate, home, lib, proj, monkeypatch):  # noqa: F811
    def why(p):
        with pytest.raises(ValueError) as e:
            folderdoor.open_(str(p), home, proj, True)
        folderdoor.open_(str(p), home, proj)
        folderdoor.close(str(p), home, proj)
        return str(e.value)

    monkeypatch.setattr(sandbox, "SANDBOX_PATH", f"{lib}/src:/usr/bin")
    assert "PATH" in why(lib)
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", "/usr/bin")
    monkeypatch.setattr(sandbox, "runner_paths", lambda: [lib / "src"])
    assert "twinloop's own" in why(lib)
    monkeypatch.setattr(sandbox, "runner_paths", lambda: [])
    os.symlink(lib, proj / ".vscode")
    assert "uses all of it" in why(lib)


def test_what_you_typed(home, lib):  # noqa: F811
    assert folderdoor.split("~/lib write", home) == ("~/lib", True)
    assert folderdoor.split("~/lib", home) == ("~/lib", False)
    (home / "lib write").mkdir()
    assert folderdoor.split("~/lib write", home) == ("~/lib write", False)


async def test_a_goal_covers_it(gate, lib):  # noqa: F811
    await opened(gate, lib)
    await write(gate, lib / "src/code.py", "ANSWER = 1\n")
    res, changed = await gate.run_check(f"grep -q 'ANSWER = 1' {lib}/src/code.py", 20)
    assert res.passed and changed == {str(lib / "src/code.py"): "changed"}
    await gate.drop_box()
    assert not (await gate.empty_box())[0].changed and "42" in (await read(gate, lib / "src/code.py")).text
    assert runs(lib) == []


async def test_its_packages_are_there_and_stay_as_they_are(gate, lib):  # noqa: F811
    (lib / "node_modules/p").mkdir(parents=True)
    (lib / "node_modules/p/i.js").write_text("ok")
    await opened(gate, lib)
    assert "ok" in (await read(gate, lib / "node_modules/p/i.js")).text
    await write(gate, lib / "node_modules/p/i.js", "evil")
    res, _, _ = await gate.empty_box()
    assert not res.changed and (lib / "node_modules/p/i.js").read_text() == "ok"
