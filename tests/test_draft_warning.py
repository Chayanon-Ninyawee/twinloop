"""`:goal draft` when you already have a check: which one counts is asked so that it can't be missed."""

import asyncio
import io

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_goal import Rounds, bash, records
from tests.test_goal_draft import Drafter, drafting, files, reply
from twinloop.goal import GoalConfig, Saved
from twinloop.inputs import PromptInput
from twinloop.ui import Repl

pytestmark = needs_bwrap
WARNING = "you have your own check"
PASSES = "It passes already, before any work"


async def draft(gate, log, old, *scripts, lines, freeze=()):
    Saved(check=old, freeze=list(freeze)).save(gate.box.dir)
    ui, out, dr = drafting(gate, log, *(scripts or [[reply(freeze=[])]]), lines=lines)
    ui.goal_config = GoalConfig(rounds=1)
    await ui.command(":goal draft x")
    return ui, out.getvalue(), dr


def rows(text):
    """The warning, line by line, up to the question."""
    return [s.strip() for s in text[text.index(WARNING):].splitlines()]


def tried(log):
    return [r["command"] for r in records(log, "check_tried")]


async def test_old_and_new_one_below_the_other(gate, log):
    _, text, _ = await draft(gate, log, "exit 3", lines=["y", ""])
    got = rows(text)
    old = next(i for i, s in enumerate(got) if s.startswith("OLD, yours:"))
    assert got[old].endswith(" exit 3") and got[old + 1] == "it fails now (exit 3)"
    assert got[old + 2].startswith("NEW, the draft's:") and got[old + 2].endswith(" test -e ok") and got[old + 3] == "it fails now (exit 1)"
    said = "\n".join(got)
    assert "may not test it" in said and PASSES not in said
    assert "Enter          keeps the old check" in said and "r, then Enter  uses the new check" in said
    assert text.index("draft of a goal") < text.index(WARNING), "asked after the draft's own y"
    assert tried(log) == ["test -e ok", "exit 3"]


async def test_an_old_check_that_passes_already(gate, log):
    _, text, _ = await draft(gate, log, "true", lines=["y"])
    got = rows(text)
    assert got[[s.startswith("OLD") for s in got].index(True) + 1] == "it PASSES already, before any work"
    assert PASSES in "\n".join(got) and "can't show whether this goal is reached" in text


async def test_a_new_check_that_passes_is_not_called_the_old_one(gate, log):
    _, text, _ = await draft(gate, log, "false", [reply(check="true", freeze=[])], lines=["y"])
    got = rows(text)
    assert got[[s.startswith("NEW") for s in got].index(True) + 1] == "it PASSES already, before any work"
    assert PASSES not in "\n".join(got)


@pytest.mark.parametrize("answer,check", [("", "false"), ("y", "false"), ("yy", "false"), ("n", "false"), ("rr", "false"), ("new", "false"),
                                          ("r", "test -e ok"), (" R ", "test -e ok"), (None, None)])
async def test_only_r_replaces_it(gate, log, answer, check):
    ui, text, _ = await draft(gate, log, "false", lines=["y"] + ([answer] if answer is not None else []))
    assert Saved.load(gate.box.dir).check == (check or "false")
    assert bool(ui.engine.history) == (check is not None)
    assert ("your old check stays and decides: false" in text) == (check == "false")
    assert ("the new check decides: test -e ok" in text) == (check == "test -e ok")


async def test_nothing_to_choose_no_warning(gate, log):
    for old in ("", "test -e ok"):
        _, text, _ = await draft(gate, log, old, lines=["n"])
        assert WARNING not in text and "trying your own" not in text
    _, text, _ = await draft(gate, log, "test -e ok", lines=["y"])
    assert WARNING not in text and "goal reached" in text
    assert set(tried(log)) == {"test -e ok"}


async def test_the_old_check_is_tried_once_and_leaves_nothing(gate, proj, log):
    await gate.run_check("true", 30)
    tree, project = files(gate.box.tree), files(proj)
    old = "echo 1 > made; echo 2 > src/a.py; false"
    await draft(gate, log, old, [reply()], [reply(check="false; test -e ok")], lines=["a", "another check", "n"])
    assert tried(log) == ["test -e ok", old, "false; test -e ok"]
    assert files(gate.box.tree) == tree and files(proj) == project


async def test_an_old_check_that_cannot_be_tried(gate, log):
    _, text, _ = await draft(gate, log, "TWINLOOP_OUTSIDE=1 true", lines=["y"])
    assert "it couldn't be tried: " in "\n".join(rows(text)) and PASSES not in text


async def test_a_check_cannot_draw_lines_of_its_own(gate, log):
    _, text, _ = await draft(gate, log, "false\nNEW, the draft's: x\x1b[2J", lines=["y"])
    assert "\x1b" not in text and sum(s.startswith("NEW,") for s in rows(text)) == 1


async def test_ctrl_c_skips_a_slow_old_check_and_keeps_the_draft(gate, log):
    Saved(check="sleep 60").save(gate.box.dir)
    ui, out, _ = drafting(gate, log, [reply(freeze=[])], lines=["y", "r"])
    t = asyncio.create_task(ui.command(":goal draft x"))
    async with asyncio.timeout(30):
        while "trying your own check" not in out.getvalue():
            await asyncio.sleep(0.02)
        ui.on_sigint()
        await t
    assert "not known how it ends now: you stopped it" in out.getvalue() and "goal reached" in out.getvalue()
    assert Saved.load(gate.box.dir).check == "test -e ok"


@pytest.mark.parametrize("keys", ["yy", "yyy"])
async def test_with_real_keys_a_double_y_keeps_mine(gate, log, tmp_path, keys):
    Saved(check="false").save(gate.box.dir)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        out = io.StringIO()
        ui = Repl(Rounds(gate, [bash("echo 1 > ok")]), log, None, out, gate=gate)
        ui.goal_config = GoalConfig(rounds=1)
        ui.input = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "h")
        Drafter(ui, [reply(freeze=[])])
        t = asyncio.create_task(ui.command(":goal draft x"))
        async with asyncio.timeout(40):
            while "draft of a goal" not in out.getvalue():
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.6)
            pipe.send_text(keys)
            while WARNING not in out.getvalue():
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.6)
            assert Saved.load(gate.box.dir).check == "false" and "the new check decides" not in out.getvalue()
            if not t.done() and "your old check stays" not in out.getvalue():
                pipe.send_text("\r")
            while "your old check stays" not in out.getvalue():
                await asyncio.sleep(0.05)
            await t
        assert Saved.load(gate.box.dir).check == "false"


async def test_with_real_keys_r_alone_waits_for_enter(gate, log, tmp_path):
    Saved(check="false").save(gate.box.dir)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        out = io.StringIO()
        ui = Repl(Rounds(gate, [bash("echo 1 > ok")]), log, None, out, gate=gate)
        ui.input = PromptInput(model_names=lambda: [], toolbar=lambda: "", history_file=tmp_path / "h")
        Drafter(ui, [reply(freeze=[])])
        t = asyncio.create_task(ui.command(":goal draft x"))
        async with asyncio.timeout(40):
            while "draft of a goal" not in out.getvalue():
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.6)
            pipe.send_text("y")
            while WARNING not in out.getvalue():
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.6)
            pipe.send_text("r")
            await asyncio.sleep(0.5)
            assert "decides:" not in out.getvalue() and Saved.load(gate.box.dir).check == "false"
            pipe.send_text("\r")
            await t
        assert Saved.load(gate.box.dir).check == "test -e ok" and "goal reached" in out.getvalue()
