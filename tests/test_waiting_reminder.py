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
    assert "which they give with :waiting: mention them and that command at the end" in BOX_GUIDANCE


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
