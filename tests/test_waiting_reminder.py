"""What waits for your yes is said again before the next task, and the agent
knows the command to name. Both are only words: nothing is decided by them."""

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate, sh  # noqa: F401
from tests.test_box_limits import chat
from twinloop.engines.fake import Say
from twinloop.gate import BOX_GUIDANCE

AGAIN = "still waits for your yes: .envrc · :waiting shows it"


def test_the_agent_knows_the_command():
    assert "which they give with the command :waiting. Mention them and that command at the end." in BOX_GUIDANCE


@needs_bwrap
async def test_it_is_said_again_before_the_next_task(gate, proj, log):  # noqa: F811
    await sh(gate, "echo 'echo hi' > .envrc")
    ui, out = chat(gate, log, Say("ok"))
    await ui.run_one("one")
    assert "1 change waits for you: .envrc · :waiting shows it" in out.getvalue() and AGAIN not in out.getvalue()
    await ui.run_one("two")
    assert out.getvalue().count(AGAIN) == 1
    assert not (proj / ".envrc").exists()                                        # saying it brought nothing out
    assert all(".envrc" not in sent for sent in ui.engine.history)               # and the agent gets nothing new


@needs_bwrap
@pytest.mark.parametrize("answer, there", [("y", True), ("n", False)])
async def test_not_after_your_answer(gate, proj, log, answer, there):  # noqa: F811
    await sh(gate, "echo 'echo hi' > .envrc")
    ui, out = chat(gate, log, Say("ok"), lines=[answer])
    await ui.run_one("one")
    await ui.cmd_waiting()
    assert (proj / ".envrc").exists() is there
    await ui.run_one("two")
    assert AGAIN not in out.getvalue()


@needs_bwrap
async def test_enter_keeps_it_waiting_and_said(gate, proj, log):  # noqa: F811
    await sh(gate, "echo 'echo hi' > .envrc; echo x > .vscode-no; mkdir .vscode; echo '{}' > .vscode/tasks.json")
    ui, out = chat(gate, log, Say("ok"), lines=["", ""])
    await ui.run_one("one")
    await ui.cmd_waiting()
    await ui.run_one("two")
    assert "still wait for your yes: " in out.getvalue() and ":waiting shows them" in out.getvalue()
    assert not (proj / ".envrc").exists() and not (proj / ".vscode/tasks.json").exists()


@needs_bwrap
async def test_a_file_you_said_yes_to_that_is_secret_by_name_doesnt_stop_the_next_task(gate, proj, log):  # noqa: F811
    """`.envrc` may hold keys, so once it's yours it leaves the box. That used to end the next start with an error."""
    await sh(gate, "echo 'echo hi' > .envrc")
    ui, out = chat(gate, log, Say("ok"), Say("ok"), lines=["y"])
    await ui.cmd_waiting()
    assert (proj / ".envrc").read_text() == "echo hi\n"
    await ui.run_one("one")
    await ui.run_one("two")
    assert (proj / ".envrc").read_text() == "echo hi\n" and not (gate.box.tree / ".envrc").exists()
    assert "couldn't" not in out.getvalue()


# -- going through them (`:waiting`) ---------------------------------------------------------------

COMMIT = "git add -A -f && git -c user.name=a -c user.email=a@b.c commit -qm work"


async def many(gate, proj, n=4, most=2):  # noqa: F811
    """The agent deletes more files than your limit lets out by themselves."""
    from twinloop.openbox import BoxConfig

    for i in range(n):
        (proj / f"old{i}.txt").write_text(f"{i}\n")
    gate.box_config = BoxConfig(max_deletes=most)
    await gate.fill_box()
    await sh(gate, "rm old*.txt; echo more >> src/a.py")


def left(proj):  # noqa: F811
    return sorted(p.name for p in proj.glob("old*.txt"))


@needs_bwrap
async def test_one_yes_for_all_the_deleted_files(gate, proj, log):  # noqa: F811
    await many(gate, proj)
    ui, out = chat(gate, log, lines=["y"])
    await ui.empty_box()
    assert len(left(proj)) == 4 and "more" in (proj / "src/a.py").read_text()   # the rest came out, they wait
    await ui.cmd_waiting()
    said = out.getvalue()
    assert "4 files the agent deleted or emptied wait together" in said and "old0.txt (deleted)" in said and "y all 4 go to the project" in said
    assert left(proj) == [] and ui.waits == 0
    from twinloop.undo import undo_last

    undo_last(proj)
    assert len(left(proj)) == 4                                                  # one step of :undo brings them back


@needs_bwrap
async def test_one_no_for_all_of_them(gate, proj, log):  # noqa: F811
    await many(gate, proj)
    ui, out = chat(gate, log, lines=["n"])
    await ui.cmd_waiting()
    assert "dropped 4 of 4" in out.getvalue() and len(left(proj)) == 4
    assert sorted(p.name for p in gate.box.tree.glob("old*.txt")) == left(proj)   # the box has yours again
    await ui.cmd_waiting()
    assert "nothing waits for you" in out.getvalue()


@needs_bwrap
@pytest.mark.parametrize("answer", ["", "a", "yes", "all"])
async def test_anything_else_is_later(gate, proj, log, answer):  # noqa: F811
    await many(gate, proj)
    ui, _ = chat(gate, log, lines=[answer])
    await ui.cmd_waiting()
    assert len(left(proj)) == 4 and not list(gate.box.tree.glob("old*.txt")) and ui.waits == 4


@needs_bwrap
async def test_one_by_one_is_still_there(gate, proj, log):  # noqa: F811
    await many(gate, proj, n=3)
    ui, out = chat(gate, log, lines=["o", "y", "n", ""])
    await ui.cmd_waiting()
    assert left(proj) == ["old1.txt", "old2.txt"] and (gate.box.tree / "old1.txt").exists() and not (gate.box.tree / "old2.txt").exists()
    assert ui.waits == 0                                                         # one is no longer more than your limit:
    await ui.empty_box()                                                         # it goes out like any other change
    assert left(proj) == ["old1.txt"]


@needs_bwrap
async def test_one_answer_is_only_for_the_deleted_files(gate, proj, log):  # noqa: F811
    """A file that runs by itself is never part of it, also when it was deleted with the others."""
    (proj / ".envrc").write_text("echo mine\n")
    await many(gate, proj)
    await sh(gate, "mkdir .vscode; echo '{}' > .vscode/tasks.json")
    ui, out = chat(gate, log, lines=["y", ""])
    await ui.cmd_waiting()
    assert left(proj) == [] and not (proj / ".vscode/tasks.json").exists()
    assert ".vscode/tasks.json: settings that programs on your computer run or obey by themselves" in out.getvalue()


@needs_bwrap
async def test_a_long_list_of_names_says_it_is_cut_and_v_shows_the_rest(gate, proj, log, monkeypatch):  # noqa: F811
    monkeypatch.setattr("twinloop.ui.MANY_SHOWN", 2)
    await many(gate, proj)
    ui, out = chat(gate, log, lines=["v", ""])
    await ui.cmd_waiting()
    said = out.getvalue()
    assert "... 2 more" in said and "v all the names" in said and "old3.txt (deleted)" in said
    assert said.count("v all the names") == 1 and len(left(proj)) == 4          # v answers nothing


@needs_bwrap
async def test_v_shows_all_of_a_long_change_and_answers_nothing(gate, proj, log, monkeypatch):  # noqa: F811
    monkeypatch.setattr("twinloop.ui.WAITING_LINES", 5)
    await sh(gate, "for i in $(seq 40); do echo \"echo line$i\"; done > .envrc")
    ui, out = chat(gate, log, lines=["v", "y"])
    await ui.cmd_waiting()
    said = out.getvalue()
    before, after = said.split("v all of it", 1)
    assert "line40" not in before and "more lines" in before and "line40" in after and "v all of it" not in after
    assert (proj / ".envrc").read_text().count("\n") == 40


@needs_bwrap
async def test_a_short_change_has_no_v(gate, proj, log):  # noqa: F811
    await sh(gate, "echo 'echo hi' > .envrc")
    ui, out = chat(gate, log, lines=["v"])
    await ui.cmd_waiting()
    assert "v all of it" not in out.getvalue() and not (proj / ".envrc").exists() and ui.waits == 1


# -- the count in the status line, and after a restart ----------------------------------------------


@needs_bwrap
async def test_the_status_line_counts_what_waits(gate, proj, log):  # noqa: F811
    ui, _ = chat(gate, log, Say("ok"), lines=["y"])
    assert "wait" not in ui.toolbar()
    await sh(gate, "echo 'echo hi' > .envrc; mkdir .vscode; echo '{}' > .vscode/tasks.json")
    await ui.run_one("one")
    assert ui.toolbar().startswith("2 wait in the box (:waiting) · ")
    await ui.cmd_waiting()                                                       # y, then Enter
    assert ui.toolbar().startswith("1 waits in the box (:waiting) · ")


@needs_bwrap
async def test_after_a_restart_you_are_told_again_and_nothing_moves(gate, proj, log):  # noqa: F811
    await sh(gate, "echo 'echo hi' > .envrc; echo more >> src/a.py")
    (proj / "src/a.py").write_text("yours\n")
    await gate.close_box()
    ui, out = chat(gate, log)                                                    # a new start: it knows nothing yet
    assert ui.waits == 0
    await ui.look_for_waiting()
    assert "from before: 2 changes wait for you: .envrc, src/a.py · :waiting shows them" in out.getvalue() and ui.waits == 2
    assert not (proj / ".envrc").exists() and (proj / "src/a.py").read_text() == "yours\n"
    assert (gate.box.tree / ".envrc").exists() and "more" in (gate.box.tree / "src/a.py").read_text()


@needs_bwrap
async def test_the_look_holds_what_bringing_out_holds(gate, proj, log):  # noqa: F811
    await many(gate, proj)
    await sh(gate, "echo 'echo hi' > .envrc; echo x > new.txt")
    looked = await gate.waits()
    assert not (proj / "new.txt").exists()
    res, _, _ = await gate.empty_box()
    assert [(h.path, h.why, h.batch) for h in looked.held] == [(h.path, h.why, h.batch) for h in res.held] and len(res.held) == 5


async def test_no_box_nothing_to_look_for(tmp_path, log):
    from twinloop.gate import PermissionGate
    from twinloop.rules import parse_rules

    assert await PermissionGate(tmp_path, log, rules=parse_rules(None, "t"), box=False).waits() is None


# -- commits ---------------------------------------------------------------------------------------


@needs_bwrap
async def test_commits_that_wait_are_named_in_waiting(gate, proj, log):  # noqa: F811
    await sh(gate, f"echo 'echo hi' > .envrc && {COMMIT}")
    ui, out = chat(gate, log, Say("ok"), lines=[""])
    await ui.run_one("one")
    assert ui.waits == 2                                                         # the file and the branch
    await ui.cmd_waiting()
    assert out.getvalue().count("commits still in the box: main: a commit holds .envrc, which waits for your yes") == 2
    await ui.run_one("two")
    assert "1 branch with commits of the agent's still waits in the box · :waiting says why" in out.getvalue()


@needs_bwrap
async def test_a_yes_lets_the_commit_out(gate, proj, log):  # noqa: F811
    await sh(gate, f"echo 'echo hi' > .envrc && {COMMIT}")
    ui, out = chat(gate, log, lines=["y"])
    await ui.cmd_waiting()
    assert "commits: main" in out.getvalue() and ui.waits == 0


@needs_bwrap
async def test_after_a_no_you_and_the_agent_hear_that_the_commit_is_stuck(gate, proj, log):  # noqa: F811
    await sh(gate, f"echo 'echo hi' > .envrc && {COMMIT}")
    ui, out = chat(gate, log, Say("ok"), Say("ok"), lines=["n"])
    await ui.cmd_waiting()
    assert "you said no to .envrc, but the agent's commits still hold it" in out.getvalue() and not (proj / ".envrc").exists()
    await ui.run_one("one")
    sent = ui.engine.history[0]
    assert "[twinloop: the user said no to these files" in sent and ".envrc" in sent and sent.endswith("one")
    await ui.run_one("two")
    assert "the user said no" not in ui.engine.history[1]                        # once


@needs_bwrap
async def test_a_no_to_a_file_no_commit_holds_tells_the_agent_nothing(gate, proj, log):  # noqa: F811
    await sh(gate, "echo 'echo hi' > .envrc")
    ui, out = chat(gate, log, Say("ok"), lines=["n"])
    await ui.cmd_waiting()
    await ui.run_one("one")
    assert "said no" not in out.getvalue() and "said no" not in ui.engine.history[0]
