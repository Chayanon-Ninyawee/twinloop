"""One way to start a goal, and it asks you first: `:goal <what you want>` without a `check:` line has the agent read the
project and ask you what it would otherwise guess. What it decides for you later is listed in full, with numbers."""

import asyncio
import io
import os
import signal
import sys
from pathlib import Path

import pytest

from tests.test_box import needs_bwrap, private_state, proj  # noqa: F401
from tests.test_box_gate import gate  # noqa: F401
from tests.test_busy_terminal import APP, Term
from tests.test_goal import bash, make, records
from tests.test_goal_draft import drafting, reply
from tests.test_questions import DB, TOOL, asking, chat, results  # noqa: F401
from twinloop import draft as D
from twinloop import goalqueue
from twinloop.engines.fake import Fail, Say, UseTool
from twinloop.goal import GoalConfig, Saved
from twinloop.inputs import EACH_HAS_ITS_CHECK, goal_hint
from twinloop.questions import FOR_AGENT, problem

INTS = {"question": "Should double() take whole numbers only?", "choices": ["whole numbers only", "any number"]}
NAME = {"question": "What should the test file be called?", "choices": ["test_double.py", "check_double.py", "double_test.py"]}
ZERO = {"question": "What should double(0) give?", "choices": ["0", "an error"]}


def asks(*questions, **kw):
    return [reply(questions=list(questions), **kw)]


# -- before the goal starts ------------------------------------------------------------------


@needs_bwrap
async def test_two_questions_with_choices_and_the_answers_are_in_the_goal_i_am_shown(gate, proj, log):
    final = reply(requirements=["double() takes whole numbers only", "its test is in check_double.py"])
    ui, out, dr = drafting(gate, log, asks(INTS, NAME), [final], lines=["1", "2", "y"])
    await ui.command(":goal double things")
    text = out.getvalue()
    assert text.count("? The agent asks you") == 2 and "question 1 of 2 before the goal starts" in text and "question 2 of 2" in text
    for part in ("│ Should double() take whole numbers only?", "1 │ whole numbers only", "2 │ any number", "3 │ double_test.py",
                 "you chose 1 │ whole numbers only", "you chose 2 │ check_double.py", "an answer approves nothing"):
        assert part in text, part
    assert "The user chose: whole numbers only" in dr.asked[1] and "The user chose: check_double.py" in dr.asked[1]
    assert "belongs in the requirements" in dr.asked[1] and len(dr.asked) == 2
    shown = text[text.index("draft of a goal"):]
    assert "  1. │ double() takes whole numbers only" in shown and "  2. │ its test is in check_double.py" in shown and "check: test -e ok" in shown
    assert "you answered (see that the requirements say the same)" in shown and "→ check_double.py" in shown and "still open" not in shown
    assert text.index("you chose 2") < text.index("trying the draft") and len(records(log, "check_tried")) == 1, "the check is tried once, after the answers"
    assert "goal reached" in text and "1. double() takes whole numbers only" in ui.engine.history[0]
    [said] = records(log, "goal_draft_answers")
    assert [a["said"] for a in said["answers"]] == ["The user chose: whole numbers only", "The user chose: check_double.py"]


@needs_bwrap
async def test_an_answer_in_my_own_words_and_one_left_to_the_agent(gate, log):
    ui, out, dr = drafting(gate, log, asks(INTS, NAME), [reply()], lines=["fractions too, please", "", "n"])
    await ui.command(":goal double things")
    text = out.getvalue()
    assert "you answered: fractions too, please" in text and "you leave it to the agent" in text
    assert "The user answered in their own words: fractions too, please" in dr.asked[1]
    assert "The user leaves this to you: decide it, and say in a requirement what you chose." in dr.asked[1]
    assert "→ fractions too, please" in text and "→ left to the agent" in text and "nothing was saved or started" in text


@needs_bwrap
async def test_an_answer_can_open_a_new_question(gate, log):
    ui, out, dr = drafting(gate, log, asks(INTS), asks(ZERO), [reply(goal="Third")], lines=["2", "1", "y"])
    await ui.command(":goal double things")
    text = out.getvalue()
    assert text.count("? The agent asks you") == 2 and text.count("question 1 of 1") == 2 and "What should double(0) give?" in text
    assert "The user chose: any number" in dr.asked[1] and "The user chose: 0" in dr.asked[2] and "any number" not in dr.asked[2]
    assert "Ask a new question only if an answer opened one" in dr.asked[1]
    assert ui.engine.history[0].startswith("Third") and len(records(log, "check_tried")) == 1


@needs_bwrap
async def test_nothing_to_ask(gate, log):
    ui, out, dr = drafting(gate, log, [reply()], lines=["y"])
    await ui.command(":goal double things")
    text = out.getvalue()
    assert "The agent asks you" not in text and "you answered" not in text and "goal reached" in text and len(dr.asked) == 1
    assert goalqueue.ASKS_FIRST in text, "twinloop says once more what sending it led to"


def test_it_is_told_to_ask_everything_that_changes_what_gets_built():
    form = " ".join(D.FORM.split())
    for part in ("ask everything where the user's answer changes what gets built", "reading the project doesn't tell you",
                 "Don't ask what the files answer", "one plain sentence that the user understands without knowing the code", "2 to 4 choices",
                 "the choice you would take comes first", "answers in their own words"):
        assert part in form, part
    assert "Usually none" not in form and "at most 5" not in form


@needs_bwrap
async def test_the_limit_of_questions_is_a_setting_and_reaching_it_is_said(gate, log):
    assert GoalConfig().max_questions == 20 and GoalConfig.parse({"max_questions": 3}, "t").max_questions == 3
    for bad in (-1, True, "3", 1.5):
        with pytest.raises(ValueError, match="max_questions"):
            GoalConfig.parse({"max_questions": bad}, "t")
    # Three questions and room for two: two are asked, and the agent is told to decide the rest.
    ui, out, dr = drafting(gate, log, asks(INTS, NAME, ZERO), asks(ZERO), lines=["1", "1", "n"])
    ui.goal_config = GoalConfig(max_questions=2)
    await ui.command(":goal double things")
    text = out.getvalue()
    assert text.count("? The agent asks you") == 2 and "question 2 of 2" in text
    assert text.count("the limit of 2 questions for one goal is reached (max_questions under [goal] in your settings)") == 1
    assert D.NO_MORE in dr.asked[1] and len(dr.asked) == 2
    shown = text[text.index("draft of a goal"):]
    assert "still open, and not asked (the agent decides these itself" in shown and "│ What should double(0) give?" in shown
    # The limit holds over several rounds of questions.
    ui, out, dr = drafting(gate, log, asks(INTS), asks(NAME), asks(ZERO), [reply()], lines=["1", "1", "n"])
    ui.goal_config = GoalConfig(max_questions=2)
    await ui.command(":goal double things")
    assert out.getvalue().count("? The agent asks you") == 2 and "the limit of 2 questions" in out.getvalue() and D.NO_MORE in dr.asked[3]
    # With 0 nothing is asked, and no extra answer of the agent is paid for.
    ui, out, dr = drafting(gate, log, asks(INTS), lines=["n"])
    ui.goal_config = GoalConfig(max_questions=0)
    await ui.command(":goal double things")
    assert "The agent asks you" not in out.getvalue() and "still open" in out.getvalue() and len(dr.asked) == 1


@needs_bwrap
async def test_the_same_questions_are_never_asked_twice_when_no_new_draft_comes(gate, log):
    ui, out, dr = drafting(gate, log, asks(INTS), [Fail("overloaded")], lines=["1", "n"])
    await ui.command(":goal double things")
    text = out.getvalue()
    assert text.count("? The agent asks you") == 1 and "no new draft" in text and "still open" in text and "nothing was saved" in text


@needs_bwrap
@pytest.mark.parametrize("lines", [["y", "n"], ["yes", "y", "n"], ["y"], []])
async def test_an_answer_approves_nothing(gate, proj, log, lines):
    """`y` at a question is an answer in your own words. Only the yes to the whole draft starts anything."""
    work = [UseTool("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"}), Say("done")]
    ui, out, dr = drafting(gate, log, asks(INTS, NAME), asks(ZERO), [UseTool("Write", {"file_path": "pwned", "content": "x"}), reply()],
                           lines=lines, work=work)
    asked = []
    ui.ask = lambda ev: asked.append(ev) or asyncio.sleep(0)
    await ui.command(":goal double things")
    text = out.getvalue()
    assert "nothing was saved or started" in text and not ui.engine.history and not goalqueue.load(gate.box.dir)
    assert not asked and not (proj / "pwned").exists() and not (gate.box.tree / "pwned").exists()
    if len(lines) >= 2:
        assert f"you answered: {lines[0]}" in text and f"The user answered in their own words: {lines[0]}" in dr.asked[1]


@needs_bwrap
async def test_ctrl_c_at_a_question_throws_the_draft_away(gate, log):
    from twinloop.inputs import INTERRUPT

    ui, out, dr = drafting(gate, log, asks(INTS), [reply()])

    async def ctrl_c(prompt, kind):
        assert kind == "question"
        return INTERRUPT

    ui.input.read = ctrl_c
    await asyncio.wait_for(ui.command(":goal double things"), 15)
    assert "nothing was saved or started" in out.getvalue() and len(dr.asked) == 1 and not ui.exit_requested


# -- the one command ----------------------------------------------------------------------------


@needs_bwrap
async def test_a_goal_with_a_check_line_starts_as_written(gate, proj, log):
    ui, out, dr = drafting(gate, log, asks(INTS), lines=[])
    await ui.command(":goal make ok\ncheck: test -e ok")
    text = out.getvalue()
    assert not dr.made and "The agent asks you" not in text and "draft of a goal" not in text
    assert "taken as written, and nothing is asked first · check: test -e ok" in text and "goal reached" in text
    assert ui.engine.history[0].startswith("make ok") and (proj / "ok").exists()


@needs_bwrap
async def test_several_pasted_goals_start_as_written_and_each_needs_its_check(gate, proj, log):
    ui, out, dr = drafting(gate, log, asks(INTS), lines=["y"], work=[bash("echo 1 > ok; echo 1 > ok2")])
    await ui.command(":goal make ok\ncheck: test -e ok\n:goal make ok2\ncheck: test -e ok2")
    text = out.getvalue()
    assert not dr.made and "2 goals, as twinloop read them" in text and text.count("goal reached") == 2 and "The agent asks you" not in text
    told = len(ui.engine.history)
    await ui.command(":goal make ok\ncheck: test -e ok\n:goal and something vague")
    text = out.getvalue()[len(text):]
    assert not dr.made and "goal 2 of 2" in text and "it has no check" in text and "send it alone without a check: line" in text
    assert len(goalqueue.load(gate.box.dir)) == 2 and len(ui.engine.history) == told, "none of the two is taken"


@needs_bwrap
async def test_draft_is_no_command_any_more_and_says_where_it_went(gate, log):
    ui, out, dr = drafting(gate, log, [reply()], lines=["y"])
    put = []
    ui.input.put_back_command = put.append
    for typed in (":goal draft", ":goal draft double things"):
        await ui.command(typed)
    text = " ".join(out.getvalue().split())
    assert text.count(":goal draft is gone: :goal <what you want> without a check: line does it now") == 2
    assert "The agent reads the project, asks you and proposes the goal with a check" in text
    assert not dr.made and not ui.engine.history and put == [":goal double things"], "your words go back into the command line, without the old word"
    from twinloop.inputs import SUBCOMMANDS

    assert "draft" not in SUBCOMMANDS[":goal"]
    help_ = io.StringIO()
    ui.r.console.file, old = help_, ui.r.console.file
    try:
        await ui.command(":help")
        ui._how_to_goal()
    finally:
        ui.r.console.file = old
    assert "goal draft" not in help_.getvalue() and "without the check: line the agent reads the project, asks you" in " ".join(help_.getvalue().split())


@needs_bwrap
async def test_without_a_check_it_does_not_start_while_a_task_runs(gate, log):
    ui, out, dr = drafting(gate, log, [reply()], lines=["y"])
    put = []
    ui.input.put_back_command = put.append
    ui.running = True
    try:
        await ui.command(":goal double things")
    finally:
        ui.running = False
    text = " ".join(out.getvalue().split())
    assert "not started: without a check: line the agent reads the project and asks you first" in text and "while a task is running" in text
    assert not dr.made and put == [":goal double things"] and not goalqueue.load(gate.box.dir)


# -- the line under the input ---------------------------------------------------------------------


def test_what_sending_it_will_do_is_read_as_the_command_reads_it():
    asks_first, written = "asks you first: no check: line", "as written · check: "
    assert goal_hint(":goal double things").startswith(asks_first)
    assert goal_hint(":goal double things\nfreeze: src").startswith(asks_first)
    assert goal_hint(":goal double things\ncheck: pytest -q") == written + "pytest -q"
    assert goal_hint(":goal a\n- b\ncheck: make test\nfreeze: tests/conftest.py") == written + "make test"
    assert goal_hint(":goal a\ncheck: x\n:goal b\ncheck: y\n:goal c\ncheck: z") == "3" + EACH_HAS_ITS_CHECK == "3 goals, as written, each with its own check"
    assert goal_hint(":goal a\ncheck: x\n:goal b").startswith("goal 2 of 2 has no check: line: sent together, each needs its own check")
    assert goal_hint(":goal a\ncheck: x\ncheck: y") == "not a goal yet: there are two check: lines"
    assert goal_hint(":goal check: x") == "not a goal yet: there is no goal above the check: line"
    assert goal_hint(":goal draft double things").startswith("the word draft is gone")
    for other in (":goal", ":goal ", ":goal continue", ":goal continue yes, do that", ":goal also one more thing", ":goal move 2 1", ":goal remove 2",
                  ":goal out", ":goal drop 3", ":goal aside", "double things", ":goalie x", ":model x", ""):
        assert goal_hint(other) == "", other
    assert goal_hint(":goal remove the old parser").startswith(asks_first), "words, not a number: a goal"
    assert goalqueue.will("double things") == goalqueue.ASKS_FIRST and "nothing starts before your yes" in goalqueue.ASKS_FIRST
    assert goal_hint(":goal x\ncheck: echo \x1b[2J") == written + "echo \\x1b[2J" or "\x1b" not in goal_hint(":goal x\ncheck: echo \x1b[2J")


def status(t):
    """The line under the input box."""
    rows = t.screen.split("\n")
    return next((row for row in reversed(rows) if "INSERT" in row or "COMMAND" in row or "NORMAL" in row), "")


def test_the_line_under_the_input_says_it_before_i_send_in_a_real_terminal(tmp_path):
    (tmp_path / "app.py").write_text(APP)
    t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), "run"])
    try:
        t.until("INSERT")
        t.send("\x1b")
        t.pump(0.3)
        t.send(":goal")
        t.pump(0.3)
        assert "asks you first" not in status(t) and "taken as written" not in status(t), "nothing to say yet"
        t.send(" double things")
        t.when(lambda: "asks you first: no check: line" in status(t), "no hint for a goal without a check")
        t.send("\ncheck: make test")  # Ctrl+J: a new line
        t.when(lambda: "as written · check: make test" in status(t), "no hint for a goal with a check")
        assert "asks you first" not in status(t) and "Enter run" in status(t) and "Ctrl+J new line" in status(t), "the keys stay visible beside it"
        t.send("\n:goal another")
        t.when(lambda: "goal 2 of 2 has no check" in status(t), "no hint for several goals")
        t.send("\ncheck: true")
        t.when(lambda: "2 goals, as written, each with" in status(t), "no hint for several goals with checks")
        t.send("\x15" * 4)
        assert "goal reached" not in t.everything and "The agent asks you" not in t.everything and "draft of a goal" not in t.everything, "only a hint"
        # In the box for tasks a line like that is a task, and nothing is said about goals.
        t.send("\x1b")
        t.pump(0.3)
        t.send("i:goal tidy up")
        t.pump(0.5)
        assert "asks you first" not in status(t), status(t)
    finally:
        os.kill(t.pid, signal.SIGKILL)
        os.waitpid(t.pid, 0)
        os.close(t.fd)


# -- what it decides later, in a list ----------------------------------------------------------------

CHOSE = {**DB, "chose": 2, "why": "The project already talks to a PostgreSQL server."}


@pytest.mark.parametrize("bad", [
    {**DB, "chose": 2}, {**DB, "why": "x"}, {**DB, "chose": 0, "why": "x"}, {**DB, "chose": 4, "why": "x"}, {**DB, "chose": True, "why": "x"},
    {**DB, "chose": "2", "why": "x"}, {**DB, "chose": 1, "why": ""}, {**DB, "chose": 1, "why": "x" * 501}, {**DB, "chose": 1, "why": 3},
    {**DB, "chose": 1, "why": "x", "more": 1},
])
def test_what_notes_a_decision(bad):
    assert problem(bad) and problem(CHOSE) is None and problem(DB) is None


@needs_bwrap
async def test_a_decision_without_a_question_is_in_the_list_with_what_was_chosen(asking, log):
    ui, out = chat(asking, log, [], UseTool(TOOL, CHOSE), Say("All done."))

    async def never():
        raise AssertionError("the list waits for nothing")

    ui.input._readline = never
    done = await asyncio.wait_for(ui.run_one("go"), 20)
    text = out.getvalue()
    assert done.reason == "completed" and "The agent asks you" not in text, "nobody is asked"
    assert results(ui)[0].startswith("Noted as number 1 of the list") and "approves nothing" in results(ui)[0]
    late = " ".join(text[text.index("All done."):].split())
    for part in ("the agent decided this for you (the words after a bar are the agent's)", "1 │ Which database?", "2 │ PostgreSQL",
                 "it chose 2 │ PostgreSQL", "its reason │ The project already talks to a PostgreSQL server.", "it decided this without asking",
                 "only a list: nothing waits for you", '"2 is wrong"'):
        assert part in late, part
    assert asking.questions.decided == [], "you have seen it"
    [rec] = records(log, "decided")
    assert (rec["chose"], rec["asked"], rec["question"]) == (2, False, "Which database?")


@needs_bwrap
async def test_a_question_nobody_answered_shows_what_was_chosen_too(asking, log):
    """During a goal nobody is asked. The agent decides, notes it, and one entry holds both."""
    other = {"question": "Keep the old command as an alias?", "choices": ["no", "yes"], "chose": 1, "why": "One way to do a thing."}
    ui, out = chat(asking, log, [], UseTool(TOOL, DB), UseTool(TOOL, {**CHOSE, "question": " which  DATABASE? "}), UseTool(TOOL, other),
                   UseTool(TOOL, {"question": "Tabs or spaces?", "choices": ["tabs", "spaces"]}), bash("echo 1 > ok"), Say("Made it."))
    ui.goal_config = GoalConfig(review=False)
    await asyncio.wait_for(ui.command(":goal make ok\ncheck: test -e ok"), 60)
    text = out.getvalue()
    assert "goal reached" in text and "The agent asks you" not in text
    told = results(ui)
    assert "Nobody answered" in told[0] and "with chose and why" in told[0] and told[1].startswith("Noted as number 1") and told[2].startswith("Noted as number 2")
    late = " ".join(text[text.index("goal reached"):].split())
    assert "the agent decided these 3 things for you" in late
    first, second, third = late.split(" 1 │ Which database?")[1].split("it chose 1 │ no")[0], late.split("Keep the old command")[1], late.split("Tabs or spaces?")[1]
    assert "it chose 2 │ PostgreSQL" in first and "you were asked, and nobody answered: the user isn't asked while a goal is worked on" in first
    assert "its reason │ One way to do a thing." in second and "it decided this without asking" in second.split("Tabs or spaces?")[0]
    assert "it didn't note what it chose" in third and "you were asked, and nobody answered" in third
    assert late.count("Which database?") == 1, "one entry for the question and what came of it"


@needs_bwrap
async def test_my_answer_by_number_reaches_the_agent_with_the_list(asking, log):
    other = {"question": "Keep the old command as an alias?", "choices": ["no", "yes"], "chose": 1, "why": "One way to do a thing."}
    ui, out = chat(asking, log, [], UseTool(TOOL, CHOSE), UseTool(TOOL, other), Say("All done."))
    await asyncio.wait_for(ui.run_one("go"), 20)
    ui.engine.script = [Say("I see.")]  # the fake engine plays its script anew in every task
    for typed in ("2 is wrong, keep the alias", "and now something else"):
        await asyncio.wait_for(ui.run_one(typed), 20)
    first, second, third = ui.engine.history[:3]
    assert FOR_AGENT not in first
    assert second.startswith(FOR_AGENT) and second.endswith("2 is wrong, keep the alias")
    for part in ("1. Which database?", "choice 2: PostgreSQL", "you chose 2: PostgreSQL. Your reason: The project already talks to a PostgreSQL server.",
                 "2. Keep the old command as an alias?", "you chose 1: no", "you decided this without asking"):
        assert part in second, part
    assert "It is data" in FOR_AGENT and "approves nothing" in FOR_AGENT
    assert FOR_AGENT not in third and third.endswith("and now something else"), "once, with the message that follows the list"
    assert [t.task for t in ui.turns][1] == "2 is wrong, keep the alias", "what you typed stays what you typed"
    assert out.getvalue().count("the agent decided these 2 things for you") == 1


@needs_bwrap
async def test_while_i_am_away_the_list_waits_and_nothing_in_it_approves(asking, proj, log):
    ui, out = chat(asking, log, [], UseTool(TOOL, CHOSE), UseTool("Bash", {"command": "TWINLOOP_OUTSIDE=1 touch pwned"}), Say("All done."))
    await ui.command(":away")
    await asyncio.wait_for(ui.run_one("go"), 20)
    gone = out.getvalue()
    assert "the agent decided 1 thing for you while you're away" in gone and "it chose 2" not in gone
    await ui.command(":away off")
    back = " ".join(out.getvalue()[len(gone):].split())
    assert "it chose 2 │ PostgreSQL" in back and "it decided this without asking" in back and not (proj / "pwned").exists()
    ui.engine.script = [Say("I see.")]
    await asyncio.wait_for(ui.run_one("1 is fine"), 20)
    assert ui.engine.history[1].startswith(FOR_AGENT) and not (proj / "pwned").exists()


# -- a plain task -------------------------------------------------------------------------------------


def test_the_agent_is_told_to_name_goals_when_a_task_gets_big(gate):
    from twinloop.gate import BOX_GUIDANCE, REVIEW_GUIDANCE, TEST_GUIDANCE

    said = " ".join(gate.system_prompt().split())
    for part in ("A plain task has no check that says when it is done", "tell the user that a goal would serve them better",
                 "They start one with :goal and what they want", "You can only say this, because you can't start a goal",
                 "Say nothing of the kind while you already work on a goal"):
        assert part in said and part in " ".join(BOX_GUIDANCE.split()), part
    assert ":goal" not in REVIEW_GUIDANCE and ":goal" not in TEST_GUIDANCE


def test_the_tool_says_when_to_note_a_decision(asking):
    about = " ".join(asking.questions.spec()[1].split())
    for part in ("To note a decision, give two more inputs", "That asks nobody", "a list the user gets when the work is over",
                 "after a question nobody answered", "whenever you chose something yourself that the user might have chosen differently"):
        assert part in about, part
    props = asking.questions.spec()[2]["properties"]
    assert set(props) == {"question", "choices", "chose", "why"} and asking.questions.spec()[2]["required"] == ["question", "choices"]


# -- the whole of it in a real terminal ---------------------------------------------------------------

DRAFTS = '''
    import json
    def drafts():
        d = FakeEngine(gate.for_draft(20), [])
        run = d.run
        def go(text):
            goal = {"goal": "Add double()", "requirements": ["double(2) is 4"], "check": "test -e n.txt", "freeze": [], "questions": []}
            if "The user answered your questions" not in text:
                goal["questions"] = [{"question": "Should double() take whole numbers only?", "choices": ["whole numbers only", "any number"]},
                                     {"question": "What should the test file be called?", "choices": ["test_double.py", "check_double.py"]}]
            else:
                goal["requirements"] += ["said: " + line.strip() for line in text.splitlines() if line.strip().startswith("The user ")][1:]
            d.script = [Wait(1.0), Say("I looked around.\\n```json\\n" + json.dumps(goal) + "\\n```")]
            return run(text)
        d.run = go
        return d
    repl.draft_engine = drafts
'''


def flat(t):
    """All that was printed, without the line breaks of a narrow screen."""
    return " ".join(t.everything.split())


@needs_bwrap
def test_the_questions_and_the_goal_in_a_real_terminal(tmp_path):
    """You type while the agent reads, so its questions wait for Tab, and a key you typed for something else answers nothing."""
    at = "    repl.input = PromptInput("
    assert APP.count(at) == 1
    (tmp_path / "app.py").write_text(APP.replace(at, DRAFTS + at))
    t = Term(["/usr/bin/env", f"PYTHONPATH={Path(__file__).parents[1] / 'src'}", sys.executable, str(tmp_path / "app.py"), str(tmp_path), "goal"])
    try:
        t.until("INSERT")
        t.send("\x1b")
        t.pump(0.3)
        t.send(":goal double things")
        t.when(lambda: "asks you first" in status(t), "no hint")
        t.send("\r")
        t.when(lambda: "no check: line, so the agent reads the project, asks you and proposes the goal with a check" in flat(t), "no check: line, so the agent reads the project, asks you and proposes the goal with a check")
        t.send("2")  # typed while the agent reads: text in the box, and no answer
        t.when(lambda: "the agent has questions before the goal starts" in flat(t), "the agent has questions before the goal starts")
        t.pump(0.5)
        assert "The agent asks you" not in flat(t) and "you chose" not in flat(t), t.everything
        t.send("\t")
        t.when(lambda: "question 1 of 2 before the goal starts" in flat(t), "question 1 of 2 before the goal starts")
        t.when(lambda: "1 to 2, or your own answer" in flat(t), "1 to 2, or your own answer")
        assert "Should double() take whole numbers only?" in flat(t) and "you chose" not in flat(t)
        t.pump(1.0)  # a key right after a question appears counts as typed for something else
        t.send("1")  # one key, as in a task
        t.when(lambda: "you chose 1" in flat(t), "you chose 1")
        t.when(lambda: "question 2 of 2" in flat(t), "question 2 of 2")
        t.pump(1.0)
        t.send("as the other tests are called\r")
        t.when(lambda: "you answered: as the other tests are called" in flat(t), "you answered: as the other tests are called")
        t.when(lambda: "the draft is ready: Tab shows it" in flat(t), "the text in the box still keeps the keyboard")
        assert "draft of a goal" not in flat(t)
        t.send("\t")
        t.when(lambda: "draft of a goal" in flat(t), "draft of a goal")
        t.when(lambda: "said: The user answered in their own words: as the other tests are called" in flat(t), "the answers are in the goal")
        assert "said: The user chose: whole numbers only" in flat(t) and "goal reached" not in flat(t)
        t.pump(1.0)
        t.send("y")
        t.when(lambda: "goal reached" in flat(t), "goal reached", 40)
    finally:
        os.kill(t.pid, signal.SIGKILL)
        os.waitpid(t.pid, 0)
        os.close(t.fd)
