"""Your limits for the box ([box] in the user config), and a file that you and
the agent both changed: yours stays, and you choose in `:waiting`."""

import io
import os
import subprocess
import sys

import pytest

from tests.test_box import make, needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate, sh  # noqa: F401
from tests.test_subagents import started
from tests.test_ui import scripted
from twinloop import sandbox
from twinloop.box import BOTH, Held, Over
from twinloop.copyback import MAX_DELETES
from twinloop.engines.fake import FakeEngine, Say
from twinloop.inputs import PlainInput
from twinloop.openbox import BoxConfig, Limits
from twinloop.ui import Repl
from twinloop.undo import undo_last

# -- [box] ----------------------------------------------------------------------------------------


def test_the_settings():
    assert BoxConfig.parse(None, "t") == BoxConfig(25, 75, 2000, 2048) and BoxConfig().max_deletes == MAX_DELETES
    got = BoxConfig.parse({"max_deletes": 0, "memory_percent": 50, "processes": 500, "disk_free_mb": 100}, "t")
    whole = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    assert got.limits() == Limits(whole // 2, 500, 100 << 20)
    assert BoxConfig().limits().processes == Limits().processes and BoxConfig().limits().disk_free == Limits().disk_free
    assert BoxConfig().limits().max_memory() == Limits().max_memory()        # the defaults are what they were


@pytest.mark.parametrize("bad", [
    [], "x", {"more": 1}, {"max_deletes": -1}, {"max_deletes": True}, {"max_deletes": "5"}, {"memory_percent": 4}, {"memory_percent": 96},
    {"memory_percent": 0.5}, {"processes": 49}, {"disk_free_mb": 99}, {"disk_free_mb": None}])
def test_wrong_settings_say_so(bad):
    with pytest.raises(ValueError, match="cfg.toml: .*box"):
        BoxConfig.parse(bad, "cfg.toml")


@pytest.mark.parametrize("most,waits", [(2, True), (3, False), (0, True)])
def test_how_many_deleted_files_wait_is_yours(proj, most, waits):  # noqa: F811
    for n in range(3):
        (proj / f"f{n}.txt").write_text("x")
    box = make(proj, max_deletes=most)
    for n in range(3):
        (box.tree / f"f{n}.txt").unlink()
    res = box.bring_out()
    assert (len(res.held) == 3) is waits and (proj / "f0.txt").exists() is waits
    if waits:
        assert "3 files it deleted or emptied" in res.held[0].why


def test_the_default_is_as_before(proj):  # noqa: F811
    for n in range(MAX_DELETES + 1):
        (proj / f"f{n}.txt").write_text("x")
    box = make(proj)
    for n in range(MAX_DELETES):
        (box.tree / f"f{n}.txt").unlink()
    assert not box.bring_out().held and not (proj / "f0.txt").exists()
    (box.tree / "big.txt").write_text("x")
    box = make(proj)
    for n in range(MAX_DELETES + 1):
        (proj / f"g{n}.txt").write_text("x")
    box.refresh()
    for n in range(MAX_DELETES + 1):
        (box.tree / f"g{n}.txt").unlink()
    assert len(box.bring_out().held) == MAX_DELETES + 1


@needs_bwrap
async def test_the_user_config_sets_them_and_a_project_cant(proj, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)
    monkeypatch.setenv("PATH", os.environ["PATH"])
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "[box]\nmax_deletes = 3\nprocesses = 300\nmemory_percent = 10\ndisk_free_mb = 500\n")
    assert code == 0 and ui.gate.box_config == BoxConfig(3, 10, 300, 500)
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert code == 0 and ui.gate.box_config == BoxConfig()
    (proj / ".twinloop.toml").write_text("[box]\nmax_deletes = 100000\n")     # anyone who can change the repo writes it
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "")
    assert ui is None or ui.gate.box_config == BoxConfig()


@needs_bwrap
async def test_the_box_is_made_with_them(proj, log):  # noqa: F811
    from twinloop.gate import PermissionGate
    from twinloop.rules import parse_rules

    g = PermissionGate(proj, log, approval_timeout=5, rules=parse_rules(None, "t"), box=True, box_config=BoxConfig(1, 20, 123, 700))
    try:
        await g.fill_box()
        assert g.box.max_deletes == 1 and g.shop.open.limits.processes == 123 and g.shop.open.limits.disk_free == 700 << 20
        assert g.box.max_deletes == g._make_box().max_deletes                 # also the one made anew before each task
    finally:
        await g.shop.close()


@needs_bwrap
async def test_a_wrong_value_stops_at_the_start(proj, tmp_path, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setattr(sandbox, "SANDBOX_PATH", None)
    monkeypatch.setenv("PATH", os.environ["PATH"])
    code, ui, _ = await started(proj, tmp_path, monkeypatch, "[box]\nprocesses = 3\n")
    assert code == 2 and ui is None and "box.processes must be a whole number, at least 50" in capsys.readouterr().err


# -- both of you changed a file ---------------------------------------------------------------------------


def both(proj):  # noqa: F811
    box = make(proj)
    (proj / "src/a.py").write_text("yours\n")
    (box.tree / "src/a.py").write_text("agent\n")
    return box


def test_the_agents_version_waits_with_both_sides_named(proj):  # noqa: F811
    box = both(proj)
    res = box.bring_out()
    (h,) = res.both
    assert res.conflicts == ["src/a.py"] and not res.held and (h.path, h.why) == ("src/a.py", BOTH)
    assert h.entry != h.yours and h.yours is not None and (proj / "src/a.py").read_text() == "yours\n"
    assert "-yours" in box.diff(h) and "+agent" in box.diff(h)                # what a yes would change


def test_your_yes_takes_the_agents_and_undo_brings_yours_back(proj):  # noqa: F811
    box = both(proj)
    (h,) = box.bring_out().both
    res = box.bring_out(approved={"src/a.py": Over(h.entry, h.yours)})
    assert res.changed == ["src/a.py"] and not res.conflicts and not res.both and (proj / "src/a.py").read_text() == "agent\n"
    assert not box.bring_out().conflicts and box.refresh() == []
    undo_last(proj, sandbox.state_dir(create=True))
    assert (proj / "src/a.py").read_text() == "yours\n"


def test_a_yes_is_for_the_two_versions_you_saw(proj):  # noqa: F811
    box = both(proj)
    (h,) = box.bring_out().both
    (proj / "src/a.py").write_text("yours, later\n")                          # you went on
    res = box.bring_out(approved={"src/a.py": Over(h.entry, h.yours)})
    assert res.conflicts == ["src/a.py"] and (proj / "src/a.py").read_text() == "yours, later\n"
    (now,) = res.both
    (box.tree / "src/a.py").write_text("agent, later\n")                      # or the agent did
    res = box.bring_out(approved={"src/a.py": Over(now.entry, now.yours)})
    assert res.conflicts == ["src/a.py"] and (proj / "src/a.py").read_text() == "yours, later\n"


def test_a_plain_yes_never_replaces_yours(proj):  # noqa: F811
    box = both(proj)
    (h,) = box.bring_out().both
    for yes in (h.entry, Over(h.entry, None), Over(None, h.yours)):
        res = box.bring_out(approved={"src/a.py": yes})
        assert res.conflicts == ["src/a.py"] and (proj / "src/a.py").read_text() == "yours\n"


def test_a_file_you_deleted_or_the_agent_deleted(proj):  # noqa: F811
    box = make(proj)
    (proj / "src/a.py").unlink()                                              # you deleted it, the agent changed it
    (box.tree / "src/a.py").write_text("agent\n")
    (proj / "run.sh").write_text("yours\n")                                   # you changed it, the agent deleted it
    (box.tree / "run.sh").unlink()
    res = box.bring_out()
    got = {h.path: h for h in res.both}
    assert set(got) == {"src/a.py", "run.sh"} and got["src/a.py"].yours is None and got["run.sh"].entry is None
    box.bring_out(approved={p: Over(h.entry, h.yours) for p, h in got.items()})
    assert (proj / "src/a.py").read_text() == "agent\n" and not (proj / "run.sh").exists()


def test_what_is_held_anyway_is_held_first(proj):  # noqa: F811
    box = make(proj)
    (proj / ".envrc").write_text("yours\n")
    (box.tree / ".envrc").write_text("agent\n")
    res = box.bring_out()
    assert [h.path for h in res.held] == [".envrc"] and not res.both and (proj / ".envrc").read_text() == "yours\n"
    res = box.bring_out(approved={".envrc": res.held[0].entry})               # a yes to what runs by itself isn't a yes to losing yours
    assert (proj / ".envrc").read_text() == "yours\n" and [h.path for h in res.both] == [".envrc"]


def chat(gate, log, *script, lines=()):  # noqa: F811
    out = io.StringIO()
    return Repl(FakeEngine(gate, list(script)), log, PlainInput(scripted(list(lines)), out), out, gate=gate), out


async def clash(gate, proj):  # noqa: F811
    await sh(gate, "echo agent > src/a.py")
    (proj / "src/a.py").write_text("yours\n")


@needs_bwrap
async def test_you_are_told_and_waiting_lets_you_take_the_agents(gate, proj, log):  # noqa: F811
    await clash(gate, proj)
    ui, out = chat(gate, log, lines=["y"])
    await ui.empty_box()
    assert "Yours are in the project, the agent's versions wait in the box: src/a.py · :waiting shows the difference" in out.getvalue()
    assert (proj / "src/a.py").read_text() == "yours\n"
    await ui.cmd_waiting()
    said = out.getvalue()
    assert "-yours" in said and "+agent" in said and "you changed it too" in said and "the agent's version replaces yours" in said
    assert (proj / "src/a.py").read_text() == "agent\n"
    await ui.cmd_waiting()
    assert "nothing waits for you" in out.getvalue()


@needs_bwrap
async def test_no_keeps_yours_and_the_box_gets_it(gate, proj, log):  # noqa: F811
    await clash(gate, proj)
    ui, out = chat(gate, log, lines=["n"])
    await ui.cmd_waiting()
    assert (proj / "src/a.py").read_text() == "yours\n" and (gate.box.tree / "src/a.py").read_text() == "yours\n"
    await ui.cmd_waiting()
    assert "nothing waits for you" in out.getvalue()


@needs_bwrap
@pytest.mark.parametrize("answer", ["", "yes", "a", "Y es"])
async def test_anything_else_leaves_both_as_they_are(gate, proj, log, answer):  # noqa: F811
    await clash(gate, proj)
    ui, _ = chat(gate, log, lines=[answer])
    await ui.cmd_waiting()
    assert (proj / "src/a.py").read_text() == "yours\n" and (gate.box.tree / "src/a.py").read_text() == "agent\n"


@needs_bwrap
async def test_the_agent_hears_of_it_once(gate, proj, log):  # noqa: F811
    await clash(gate, proj)
    ui, out = chat(gate, log, Say("ok"))
    await ui.run_one("one")
    sent = ui.engine.history[0]
    assert "[twinloop: the user changed these files too, after you did: " in sent and "src/a.py" in sent and sent.endswith("one")
    assert ":waiting shows the difference, and you choose" in out.getvalue()
    await ui.run_one("two")
    assert "the user changed these files too" not in ui.engine.history[1]


def test_held_keeps_its_shape():
    assert Held("a", "why", None) == Held("a", "why", None, None)             # older callers and kept work still fit


# -- the agent hears what became of its commits ------------------------------------------------


@needs_bwrap
async def test_the_agent_hears_once_that_its_commits_did_not_come_out(gate, proj, log):  # noqa: F811
    """Until now only you were told ("commits still in the box"), and the agent
    went on as if its commits were in your repository."""
    ok, _, text = await sh(gate, "git -c user.name=a -c user.email=a@b.c commit -q --amend -m rewritten")
    assert ok, text
    ui, out = chat(gate, log, Say("ok"))
    await ui.run_one("one")
    assert "commits still in the box: main: it rewrites commits you already have" in out.getvalue()
    await ui.run_one("two")
    sent = ui.engine.history[1]
    assert "[twinloop: these commits of yours didn't come out of the box after the last task" in sent
    assert "main: it rewrites commits you already have" in sent and sent.endswith("two")
    await ui.run_one("three")
    assert "didn't come out of the box" not in ui.engine.history[2]


@needs_bwrap
async def test_the_agent_hears_once_that_the_boxs_git_is_older_than_yours(gate, proj, log):  # noqa: F811
    ok, _, text = await sh(gate, "git -c user.name=a -c user.email=a@b.c commit -q --amend -m rewritten")
    assert ok, text
    ui, out = chat(gate, log, Say("ok"))
    await ui.run_one("one")
    assert "wasn't renewed" not in ui.engine.history[0]
    subprocess.run(["git", "-C", str(proj), "-c", "user.name=u", "-c", "user.email=u@b.c", "commit", "-q", "--allow-empty", "-m", "yours"],
                   check=True)
    await ui.run_one("two")
    assert "aren't in the box yet" in out.getvalue() and ":waiting says why they didn't come out" in out.getvalue()
    assert "[twinloop: the box's git wasn't renewed from the user's before this task" in ui.engine.history[1]
    await ui.run_one("three")
    assert "wasn't renewed" not in ui.engine.history[2]


def test_the_agent_is_told_whose_git_it_sees():
    from twinloop import gate as g

    text = next(v for v in vars(g).values() if isinstance(v, str) and "# How your work reaches the user" in v)
    assert "The box's git is a copy of the user's, renewed before a task when theirs changed." in text
    assert "an unfinished rebase or cherry-pick are the user's as they were then" in text
